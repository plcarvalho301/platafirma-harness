"""Medição dos pacotes antigos de exportação, sem gravar: o que há em cada um e quanto a telemetria já tem.

Roda antes da carga, porque o balde das falas só acumula e a regra de contar uma vez se confere por números.
Cada linha devolvida leva nome de campo e contagem. Nenhum valor de campo sai daqui, nem nome de arquivo ou
de pasta que o dono escolheu: o caderno aparece pelo número de ordem.
"""
from __future__ import annotations

import json
import os
import re
import zipfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path, PurePosixPath
from typing import IO, Any, NamedTuple

import raizes

from conversas import exportacoes
from conversas.banco import Banco
from conversas.comum import Sinal, ler_instante
from conversas.contar_uma_vez import LerFala
from conversas.medicao_de_cadernos import (
    medir_cadernos,
    numerar_cadernos,
    pasta_do_caderno,
)
from conversas.medicao_de_contar_uma_vez import EnvioMedido, MedicaoDeContarUmaVez

_ENVIO_DA_ANTHROPIC = "instrumento:exportacao-anthropic-envio"
_RE_ROTULO = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,40}")
_RE_CAMPO = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}")
_RE_EXTENSAO = re.compile(r"\.[a-z0-9]{1,5}")
# Pastas que o programa de origem nomeia; qualquer outra leva nome que o dono deu e sai como `outra`.
_PASTAS_DO_PROGRAMA = frozenset({
    "Takeout", "NotebookLM", "My Activity", "Gemini Apps", "Gemini", "Skills", "Gemini in Workspace",
    "Conversation History", "claude_code_cloud", "channels", "claude_profile", "design_chats", "artifacts",
    "memories", "projects",
})
_FORMAS_MOSTRADAS = 120
_FUNDO_DA_FORMA = 5
# O argumento da chamada tem os nomes que cada ferramenta escolhe.
_SEM_DESCER = frozenset({"input"})


class _Casa(NamedTuple):
    """O que a medição lê da casa: a telemetria e o texto da fala no balde."""

    banco: Banco
    ler_fala: LerFala


def _rotulo(valor: Any) -> str:
    """O valor de um campo de vocabulário fechado, como o papel e o tipo do bloco; o resto vira `outro`."""
    return valor if isinstance(valor, str) and _RE_ROTULO.fullmatch(valor) else "outro"


def _campo(nome: str) -> str:
    return nome if _RE_CAMPO.fullmatch(nome) else "*"


def _forma(valor: Any, caminho: str, formas: Counter[str], fundo: int = _FUNDO_DA_FORMA) -> None:
    """Conta os caminhos de campo de um valor, com o tipo de cada folha e sem valor nenhum."""
    if isinstance(valor, dict) and fundo:
        tipo = valor.get("type")
        if isinstance(tipo, str) and _RE_ROTULO.fullmatch(tipo):
            caminho = f"{caminho}<{tipo}>"
        for nome, filho in valor.items():
            if nome in _SEM_DESCER:
                formas[f"{caminho}.{nome}:{type(filho).__name__}"] += 1
            else:
                _forma(filho, f"{caminho}.{_campo(nome)}", formas, fundo - 1)
    elif isinstance(valor, list) and valor and fundo:
        for filho in valor:
            _forma(filho, f"{caminho}[]", formas, fundo - 1)
    else:
        formas[f"{caminho}:{type(valor).__name__}"] += 1


def _contagens(conta: Counter[str], formas: Counter[str] | None = None) -> Iterator[str]:
    for nome, n in sorted(conta.items()):
        yield f"{nome}={n}"
    if formas:
        for caminho, n in formas.most_common(_FORMAS_MOSTRADAS):
            yield f"forma {caminho}={n}"
        if len(formas) > _FORMAS_MOSTRADAS:
            yield f"forma: outros {len(formas) - _FORMAS_MOSTRADAS} caminhos"


def _registros(fluxo: IO[bytes]) -> list[dict[str, Any]]:
    """Os registros de um arquivo pequeno: a lista, ou a lista única dentro de um objeto.

    O arquivo que não é JSON levanta `ValueError`, e quem mede o conta como não lido.
    """
    lido = json.load(fluxo)
    if isinstance(lido, dict):
        listas = [v for v in lido.values() if isinstance(v, list)]
        lido = listas[0] if len(listas) == 1 else [lido]
    return [r for r in lido if isinstance(r, dict)] if isinstance(lido, list) else []


def _contar_blocos(papel: str, blocos: Any, conta: Counter[str], formas: Counter[str] | None = None) -> None:
    """Os blocos de uma mensagem por papel e tipo, e as chamadas com e sem o número delas."""
    for bloco in blocos if isinstance(blocos, list) else []:
        if not isinstance(bloco, dict):
            continue
        tipo = _rotulo(bloco.get("type"))
        conta[f"blocos de {papel} do tipo {tipo}"] += 1
        if tipo == "tool_use":
            conta["chamadas com número" if bloco.get("id") else "chamadas sem número"] += 1
        elif tipo == "tool_result":
            conta["retornos com o número da chamada" if bloco.get("tool_use_id") else "retornos sem o número"] += 1
        if formas is not None:
            formas.update(f"bloco<{tipo}>.{_campo(nome)}" for nome in bloco)


def _envios_da_conversa(sinais: list[Sinal]) -> list[EnvioMedido]:
    chamadas = Counter(s.turno for s in sinais if s.tipo == "chamada")
    respostas: defaultdict[str | None, list[str]] = defaultdict(list)
    for sinal in sinais:
        if sinal.tipo == "inferencia" and sinal.payload.get("resposta"):
            respostas[sinal.turno].append(sinal.payload["resposta"])
    return [
        EnvioMedido(s.ts, s.fala.texto, s.sessao, chamadas[s.turno], "\n".join(respostas[s.turno]))
        for s in sinais if s.fala is not None
    ]


def _medir_conversas(fluxo: IO[bytes], casa: _Casa) -> Iterator[str]:
    """As conversas do claude.ai: mensagens, blocos, chamadas e a regra de contar uma vez."""
    conta: Counter[str] = Counter()
    formas: Counter[str] = Counter()
    uma_vez = MedicaoDeContarUmaVez(casa.banco, casa.ler_fala, _ENVIO_DA_ANTHROPIC)
    for item in exportacoes.itens_da_lista(fluxo):
        conta["conversas"] += 1
        for mensagem in item.get("chat_messages") or []:
            if isinstance(mensagem, dict):
                papel = _rotulo(mensagem.get("sender"))
                conta["mensagens"] += 1
                conta[f"mensagens de {papel}"] += 1
                _contar_blocos(papel, mensagem.get("content"), conta, formas)
        uma_vez.somar(_envios_da_conversa(exportacoes.sinais_da_conversa(item, "medicao", "medicao")))
    yield from _contagens(conta, formas)
    yield from uma_vez.linhas()


def _medir_mensagens_dos_canais(fluxo: IO[bytes], casa: _Casa) -> Iterator[str]:
    """As mensagens dos canais do Claude Code na nuvem, com a regra de contar uma vez nas da conta do dono."""
    conta: Counter[str] = Counter()
    formas: Counter[str] = Counter()
    envios: list[EnvioMedido] = []
    for registro in _registros(fluxo):
        autores = (("conta", "author_account_uuid"), ("agente", "author_agent_id"), ("rotina", "author_routine_id"))
        autor = next((nome for nome, campo in autores if registro.get(campo)), "outro")
        conta["mensagens"] += 1
        conta[f"mensagens de {autor} no formato {_rotulo(registro.get('body_format'))}"] += 1
        _forma(registro, "mensagem", formas)
        ts, texto = ler_instante(registro.get("created_at")), registro.get("text")
        if autor == "conta" and ts is not None and isinstance(texto, str) and texto.strip():
            envios.append(EnvioMedido(ts, texto.strip()))
    uma_vez = MedicaoDeContarUmaVez(casa.banco, casa.ler_fala, _ENVIO_DA_ANTHROPIC)
    uma_vez.somar(envios)
    yield from _contagens(conta, formas)
    yield from uma_vez.linhas()


def _medir_transcricao_dos_canais(fluxo: IO[bytes], _: _Casa) -> Iterator[str]:
    """A transcrição das sessões dos canais: entradas por papel, blocos e a forma de cada um."""
    conta: Counter[str] = Counter()
    formas: Counter[str] = Counter()
    sessoes: set[Any] = set()
    for registro in _registros(fluxo):
        papel = _rotulo(registro.get("role"))
        sessoes.add(registro.get("session_id"))
        conta["entradas"] += 1
        conta[f"entradas de {papel}"] += 1
        partes = registro.get("parts")
        conta["entradas em mais de uma parte"] += isinstance(partes, int) and partes > 1
        conta["entradas com o instante"] += ler_instante(registro.get("created_at")) is not None
        _contar_blocos(papel, registro.get("content"), conta)
        _forma(registro, f"entrada<{papel}>", formas)
    conta["sessões"] = len(sessoes)
    yield from _contagens(conta, formas)


def _medir_conversa_de_design(fluxo: IO[bytes], _: _Casa) -> Iterator[str]:
    """A conversa de design: mensagens por papel e a forma delas."""
    conta: Counter[str] = Counter()
    formas: Counter[str] = Counter()
    for registro in _registros(fluxo):
        papel = _rotulo(registro.get("role"))
        conta["mensagens"] += 1
        conta[f"mensagens de {papel}"] += 1
        _forma(registro, f"mensagem<{papel}>", formas)
    yield from _contagens(conta, formas)


def _medir_atividade_do_gemini(fluxo: IO[bytes], _: _Casa) -> Iterator[str]:
    """A atividade do Gemini: registros, pedidos e quantos trazem a resposta e a conversa."""
    conta: Counter[str] = Counter()
    formas: Counter[str] = Counter()
    for registro in _registros(fluxo):
        conta["registros"] += 1
        if str(registro.get("title") or "").startswith("Prompted"):
            conta["pedidos"] += 1
            conta["pedidos com resposta"] += bool(registro.get("safeHtmlItem"))
            conta["pedidos com o link da conversa"] += "gemini.google.com/app/" in json.dumps(registro.get("details"))
        _forma(registro, "registro", formas, 3)
    yield from _contagens(conta, formas)


def _medir_conversa_do_workspace(fluxo: IO[bytes], _: _Casa) -> Iterator[str]:
    """Uma conversa do Gemini no Workspace: os turnos por tipo e a forma de cada um."""
    conta: Counter[str] = Counter()
    formas: Counter[str] = Counter()
    conta["conversas"] += 1
    for turno in _registros(fluxo):
        for tipo, corpo in turno.items():
            conta[f"turnos do tipo {_rotulo(tipo)}"] += 1
            _forma(corpo, f"turno<{_rotulo(tipo)}>", formas)
    yield from _contagens(conta, formas)


Medidor = Callable[[IO[bytes], _Casa], Iterator[str]]
# O arquivo de conversa de cada formato, pelo fim do caminho ou pela pasta em que está.
_MEDIDORES: tuple[tuple[str, Callable[[PurePosixPath], bool], Medidor], ...] = (
    ("conversas do claude.ai", lambda c: c.name == "conversations.json", _medir_conversas),
    ("mensagens dos canais", lambda c: c.parts[-2:] == ("channels", "messages.json"), _medir_mensagens_dos_canais),
    ("transcrição dos canais", lambda c: c.name == "channel_session_transcripts.json", _medir_transcricao_dos_canais),
    ("conversa de design", lambda c: c.parent.name == "design_chats", _medir_conversa_de_design),
    ("atividade do Gemini", lambda c: c.name == "MyActivity.json", _medir_atividade_do_gemini),
    ("Gemini no Workspace", lambda c: c.parent.name == "Conversation History", _medir_conversa_do_workspace),
)


def _lugar(caminho: PurePosixPath, cadernos: dict[str, int]) -> tuple[str, str]:
    """A pasta e a extensão do arquivo, sem nome que o dono tenha dado."""
    pasta = pasta_do_caderno(caminho, cadernos) or "/".join(
        parte if parte in _PASTAS_DO_PROGRAMA else "outra" for parte in caminho.parts[:-1]
    )
    extensao = caminho.suffix.lower()
    return pasta or ".", extensao if _RE_EXTENSAO.fullmatch(extensao) else "sem-extensao"


def _medir_arquivo(
    pacote: zipfile.ZipFile, membro: zipfile.ZipInfo, soma: Counter[str], medir: Medidor, casa: _Casa
) -> None:
    """Junta a medição do arquivo à conta do formato dele, que pode ter vários arquivos no pacote."""
    try:
        with pacote.open(membro) as fluxo:
            linhas = list(medir(fluxo, casa))
    except ValueError:
        soma["arquivos que não se leram"] += 1
        return
    for linha in linhas:
        nome, _, n = linha.rpartition("=")
        if n.isdecimal():
            soma[nome] += int(n)
        else:
            # A linha que não é contagem diz por que a medição parou, e sai como veio.
            soma[linha] += 1


def _medir_pacote(caminho: Path, casa: _Casa) -> Iterator[str]:
    if not os.access(caminho, os.R_OK):
        yield "esta conta não lê o arquivo"
        return
    if not zipfile.is_zipfile(caminho):
        yield f"incompleto, com bytes={caminho.stat().st_size}"
        return
    with zipfile.ZipFile(caminho) as pacote:
        membros = [m for m in pacote.infolist() if not m.is_dir()]
        caminhos = [PurePosixPath(m.filename) for m in membros]
        cadernos = numerar_cadernos(caminhos)
        yield f"bytes={caminho.stat().st_size} arquivos={len(membros)} cadernos={len(cadernos)}"
        for (pasta, extensao), n in sorted(Counter(_lugar(c, cadernos) for c in caminhos).items()):
            yield f"pasta {pasta} extensão {extensao} arquivos={n}"
        somas: dict[str, Counter[str]] = defaultdict(Counter)
        for membro, interno in zip(membros, caminhos, strict=True):
            for formato, serve, medir in _MEDIDORES:
                if serve(interno):
                    _medir_arquivo(pacote, membro, somas[formato], medir, casa)
        for formato, conta in somas.items():
            for nome, n in conta.items():
                yield f"{formato}: {nome}={n}"
        yield from medir_cadernos(pacote, membros, cadernos)


def _carregado_das_exportacoes(banco: Banco) -> str:
    """Quanto das exportações a telemetria já tem, para ver que a medição não gravou."""
    fontes = banco.consultar("SELECT count(*) FROM vista.fonte WHERE starts_with(endereco, 'exportacao/')")[0][0]
    envios = banco.consultar(
        "SELECT count(*) FROM vista.envio WHERE starts_with(instrumento, 'instrumento:exportacao-')"
    )[0][0]
    return f"fontes de exportação na conta={fontes} envios de exportação={envios}"


def medir_guardados(banco: Banco, ler_fala: LerFala, so: Sequence[str] = ()) -> Iterator[str]:
    """Mede os pacotes antigos guardados na instância, ou só os nomeados em `so`, sem gravar nada.

    O pacote que ainda não chegou inteiro diz só quantos bytes tem.
    """
    raiz = raizes.instancia() / "var" / "carga-de-conversas" / exportacoes.PROGRAMA
    pasta = exportacoes.PASTA_DO_PACOTE_ANTIGO.rstrip("/")
    try:
        pastas = len(list(raiz.glob(f"*/{pasta}")))
        pacotes = sorted(raiz.glob(f"*/{pasta}/*.zip"), key=lambda c: c.name)
    except OSError as erro:
        yield f"pasta dos pacotes guardados sem leitura ({type(erro).__name__})"
        return
    # Mais pastas que pacotes é pacote por chegar ou pasta que esta conta não lê.
    yield f"pastas de pacote antigo={pastas} pacotes={len(pacotes)}"
    yield f"antes: {_carregado_das_exportacoes(banco)}"
    casa = _Casa(banco, ler_fala)
    for caminho in pacotes:
        if not so or caminho.name in so:
            for linha in _medir_pacote(caminho, casa):
                yield f"{caminho.name}: {linha}"
    yield f"depois: {_carregado_das_exportacoes(banco)}"
