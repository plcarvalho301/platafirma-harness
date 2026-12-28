# componente: componente:verbo-repo
"""Lado do disco da pasta solta: roda como `claudinho`, com o pedido em JSON na entrada padrão.

A raiz é conferida a cada pedido: precisa ser uma pasta dentro da casa da conta, já resolvidos os
links simbólicos. Ler, gravar e retirar são os mesmos da bancada de git, com as mesmas recusas.
"""
from __future__ import annotations

import json
import os
import pwd
import re
import sys
import time
import unicodedata
from collections import deque
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cliente_io.fatiar import _detectar_binario  # noqa: E402
from dev.bancada import (  # noqa: E402
    ConfigBancada,
    OpcoesBuscaTexto,
    OpcoesGravacao,
    OpcoesLeituraArquivo,
    ResultadoOperacao,
    ServicoBancada,
    _caminho_de_busca,
    _eh_caminho_vedado_leitura,
    resolver_caminho_seguro,
)
from dev.forge import ConfigForge, Forge  # noqa: E402
from dev.portas import DetalheErro, ErroDev  # noqa: E402

_TETO_ARQUIVO = 16 * 1024 * 1024
_TETO_LINHAS = 1000
_TETO_PASTAS = 300
_TETO_LINHA_ACHADA = 500
_NIVEIS_SEM_TERMO = 2
_PRAZO_S = 60


def _tamanho(n: int) -> str:
    valor = float(n)
    for unidade in ("B", "KB", "MB", "GB"):
        if valor < 1024:  # noqa: PLR2004
            break
        valor /= 1024
    else:
        unidade = "TB"
    return f"{n} B" if unidade == "B" else f"{valor:.1f} {unidade}"


def _data(instante: float) -> str:
    return datetime.fromtimestamp(instante).strftime("%Y-%m-%d %H:%M")


def _sem_acento(texto: str) -> str:
    base = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in base if not unicodedata.combining(c)).casefold()


def _eh_binario(arquivo: Path) -> bool:
    with arquivo.open("rb") as fh:
        return _detectar_binario(fh.read(8192)) is not None


def _casa_da_conta() -> Path:
    return Path(pwd.getpwuid(os.geteuid()).pw_dir).resolve()


def _raiz_conferida(bruto: str) -> Path:
    casa = _casa_da_conta()
    real = Path(bruto).resolve()
    if not Path(bruto).is_absolute() or real == casa or not real.is_relative_to(casa):
        raise ErroDev(
            2,
            "pasta-fora-da-conta",
            DetalheErro(
                onde="pasta",
                recebido=bruto,
                regra=f"A pasta solta precisa ficar dentro de {casa}, já resolvidos os links simbólicos.",
                cura=f"Informe o caminho absoluto de uma pasta dentro de {casa}.",
                proximo="dev listar pasta",
                fatos={"caminho": bruto},
            ),
        )
    if not real.is_dir():
        raise ErroDev(
            1,
            "pasta-inexistente",
            DetalheErro(
                onde="pasta",
                recebido=bruto,
                regra="O caminho precisa ser uma pasta que existe.",
                cura="Confira o caminho com 'dev listar pasta --termo <parte-do-nome>'.",
                proximo="dev listar pasta",
                fatos={"caminho": bruto},
            ),
        )
    return real


def validar(raiz: Path) -> ResultadoOperacao:
    """Confere a pasta que vai ser declarada."""
    return ResultadoOperacao(primeira_linha=str(raiz), dados={"caminho": str(raiz)})


def achar(termo: str | None, declaradas: dict[str, str]) -> ResultadoOperacao:
    """Percorre a casa da conta em largura, somando o tamanho nas pastas que vão aparecer.

    Sem termo aparecem os dois primeiros níveis; com termo, a pasta de qualquer nível cujo nome o contém.
    """
    casa = _casa_da_conta()
    procurado = _sem_acento(termo) if termo else None
    achadas: list[dict[str, Any]] = []
    sem_acesso = 0
    sobraram = 0
    fim = time.monotonic() + _PRAZO_S
    fila: deque[tuple[str, int, tuple[dict[str, Any], ...]]] = deque([(str(casa), 0, ())])
    while fila and time.monotonic() < fim:
        pasta, nivel, donas = fila.popleft()
        try:
            itens = sorted(os.scandir(pasta), key=lambda e: e.name)
        except OSError:
            sem_acesso += 1
            continue
        for item in itens:
            try:
                st = item.stat(follow_symlinks=False)
                eh_dir = item.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if not eh_dir:
                for dona in donas:
                    dona["bytes"] += st.st_size
                continue
            aparece = nivel < _NIVEIS_SEM_TERMO if procurado is None else procurado in _sem_acento(item.name)
            filhas = donas
            if aparece and "/.git/" not in item.path:
                if len(achadas) < _TETO_PASTAS:
                    registro = {
                        "caminho": item.path,
                        "bytes": 0,
                        "alterada_em": _data(st.st_mtime),
                        "nome": declaradas.get(item.path),
                    }
                    achadas.append(registro)
                    filhas = (*donas, registro)
                else:
                    sobraram += 1
            fila.append((item.path, nivel + 1, filhas))
    achadas.sort(key=lambda r: r["caminho"])
    linhas = [
        f"{_tamanho(r['bytes'])} · {r['alterada_em']} · {r['caminho']}"
        + (f" · declarada como pasta:{r['nome']}" if r["nome"] else "")
        for r in achadas
    ]
    if fila:
        linhas.append("aviso: o prazo acabou antes do fim; há tamanho a menor e pode faltar pasta. Use --termo.")
    if sobraram:
        linhas.append(f"aviso: mais {sobraram} pasta(s) não couberam. Use --termo com mais do nome.")
    if sem_acesso:
        linhas.append(f"aviso: {sem_acesso} pasta(s) sem acesso para a conta ficaram fora da soma.")
    rotulo = f" com «{termo}» no nome" if termo else ""
    return ResultadoOperacao(
        primeira_linha=f"pastas de {casa}{rotulo} · {len(achadas)}",
        linhas=tuple(linhas),
        dados={
            "raiz": str(casa),
            "pastas": achadas,
            "total": len(achadas) + sobraram,
            "parcial": bool(fila or sobraram),
            "sem_acesso": sem_acesso,
        },
    )


class _PastaSolta(ServicoBancada):
    """A bancada de git com o que é do git desligado e a raiz fixa na pasta declarada."""

    def __init__(self, raiz: Path) -> None:
        super().__init__(ConfigBancada(raiz_bancada=raiz, forge=Forge(ConfigForge(urls_familias={}))))

    def resolver_bancada(self, repositorio: str, card: str | None) -> Path:
        del repositorio, card
        return self.raiz

    def _validar_escrita(self, wt: Path, ato: str, caminho: str, card: str | None) -> None:
        """A trava de arquivo de teste vale para ramo de código, que a pasta solta não tem."""

    def _marcar_conflito_resolvido_se_em_rebase(self, wt: Path, caminho: str, *, removido: bool = False) -> None:
        """Sem git, não há conflito a marcar."""

    def _arquivos(self, base: Path) -> Iterator[tuple[str, os.stat_result | None, str]]:
        """Arquivos sob `base` em ordem de caminho, sem seguir link; pasta sem acesso sai sem `stat`."""
        pilha = [base]
        while pilha:
            atual = pilha.pop()
            if not atual.is_dir() or atual.is_symlink():
                yield atual.relative_to(self.raiz).as_posix(), atual.lstat(), ""
                continue
            try:
                itens = sorted(os.scandir(atual), key=lambda e: e.name)
            except OSError:
                yield atual.relative_to(self.raiz).as_posix() + "/", None, "sem acesso"
                continue
            pastas = []
            for item in itens:
                if item.is_dir(follow_symlinks=False):
                    pastas.append(Path(item.path))
                    continue
                rel = Path(item.path).relative_to(self.raiz).as_posix()
                nota = "link simbólico" if item.is_symlink() else ""
                try:
                    yield rel, item.stat(follow_symlinks=False), nota
                except OSError:
                    yield rel, None, "sem acesso"
            pilha.extend(reversed(pastas))

    def _base(self, pasta: str, caminho: str | None) -> Path:
        limpo = _caminho_de_busca(caminho)
        if limpo is None:
            return self.raiz
        alvo = resolver_caminho_seguro(self.raiz, limpo)
        if not alvo.exists():
            raise ErroDev(
                1,
                "arquivo-inexistente",
                DetalheErro(
                    onde="pasta",
                    recebido=limpo,
                    regra="O caminho pedido precisa existir na pasta.",
                    cura="Liste a pasta para conferir o caminho exato.",
                    proximo=f"dev listar bancada {pasta}",
                ),
            )
        return alvo.resolve()

    def listar_arquivos(self, pasta: str, caminho: str | None) -> ResultadoOperacao:
        """Lista arquivos com tamanho e data; o que o leitor geral não abre sai só com o nome."""
        arquivos: list[dict[str, Any]] = []
        linhas: list[str] = []
        total = soma = 0
        fim = time.monotonic() + _PRAZO_S
        parou = False
        for rel, st, nota in self._arquivos(self._base(pasta, caminho)):
            if time.monotonic() > fim:
                parou = True
                break
            total += 1
            soma += st.st_size if st else 0
            if len(linhas) >= _TETO_LINHAS:
                continue
            vedado = _eh_caminho_vedado_leitura(rel, self.raiz)
            nota = nota or ("só o nome: o leitor geral não abre" if vedado else "")
            medida = f"{_tamanho(st.st_size)} · {_data(st.st_mtime)}" if st else "- · -"
            linhas.append(f"{medida} · {rel}" + (f" · {nota}" if nota else ""))
            arquivos.append({
                "caminho": rel,
                "bytes": st.st_size if st else None,
                "alterado_em": _data(st.st_mtime) if st else None,
                "nota": nota or None,
            })
        if total > len(linhas) or parou:
            linhas.append(
                f"aviso: aparecem {len(arquivos)} de {'mais de ' if parou else ''}{total}. "
                f"Peça uma subpasta: dev listar bancada {pasta} <subpasta>"
            )
        return ResultadoOperacao(
            primeira_linha=f"{pasta} · {self.raiz} · {total} arquivo(s) · {_tamanho(soma)}",
            linhas=tuple(linhas),
            dados={
                "pasta": pasta,
                "raiz": str(self.raiz),
                "arquivos": arquivos,
                "total": total,
                "bytes": soma,
                "parcial": total > len(arquivos) or parou,
            },
        )

    def ler_da_pasta(self, pasta: str, caminho: str, opcoes: OpcoesLeituraArquivo) -> ResultadoOperacao:
        """Lê pelo caminho comum, depois de barrar o binário e o arquivo grande demais para a memória."""
        alvo = resolver_caminho_seguro(self.raiz, caminho)
        if alvo.is_file() and not _eh_caminho_vedado_leitura(caminho, self.raiz):
            tamanho = alvo.stat().st_size
            motivo = f"tem {_tamanho(tamanho)}" if tamanho > _TETO_ARQUIVO else "é binário" if _eh_binario(alvo) else ""
            if motivo:
                raise ErroDev(
                    2,
                    "arquivo-fora-da-leitura",
                    DetalheErro(
                        onde="dev ler",
                        recebido=caminho,
                        regra=f"A leitura serve arquivo de texto de até {_tamanho(_TETO_ARQUIVO)}.",
                        cura="Escolha um arquivo de texto menor.",
                        proximo=f"dev listar bancada {pasta}",
                        fatos={"caminho": caminho, "motivo": motivo, "pasta": pasta},
                    ),
                )
        return self.ler_arquivo(pasta, None, caminho, opcoes)

    def procurar_na_pasta(self, pasta: str, opcoes: OpcoesBuscaTexto) -> ResultadoOperacao:
        """Procura o termo linha a linha e diz quantos arquivos ficaram fora da busca."""
        try:
            padroes = [
                re.compile(re.escape(t) if opcoes.literal else t, re.IGNORECASE if opcoes.ignore_case else 0)
                for t in opcoes.termos
            ]
        except re.error as exc:
            raise ErroDev(
                2,
                "forma-invalida",
                DetalheErro(
                    onde="dev ler --termo",
                    recebido=" | ".join(opcoes.termos),
                    regra=f"Expressão de busca inválida ({exc}).",
                    cura="Use --literal (-F) para texto fixo ou corrija a expressão regular.",
                    proximo="dev ler --help",
                ),
            ) from exc
        achadas: list[str] = []
        fora = {"vedado(s)": 0, "binário(s)": 0, "grande(s) demais": 0, "sem acesso": 0}
        fim = time.monotonic() + _PRAZO_S
        parou = False
        for rel, st, nota in self._arquivos(self._base(pasta, opcoes.caminho)):
            if time.monotonic() > fim or len(achadas) >= _TETO_LINHAS:
                parou = True
                break
            if nota == "link simbólico":
                continue
            if _eh_caminho_vedado_leitura(rel, self.raiz):
                fora["vedado(s)"] += 1
                continue
            if st is None:
                fora["sem acesso"] += 1
                continue
            if st.st_size > _TETO_ARQUIVO:
                fora["grande(s) demais"] += 1
                continue
            try:
                dados = (self.raiz / rel).read_bytes() if (self.raiz / rel).is_file() else b""
            except OSError:
                fora["sem acesso"] += 1
                continue
            if _detectar_binario(dados[:8192]) is not None:
                fora["binário(s)"] += 1
                continue
            for numero, linha in enumerate(dados.decode("utf-8", "replace").splitlines(), 1):
                if any(p.search(linha) for p in padroes):
                    achadas.append(f"{rel}:{numero}:{linha[:_TETO_LINHA_ACHADA]}")
        res = self._montar_resultado_busca(pasta, "", opcoes, achadas[:_TETO_LINHAS], f"na pasta {pasta}")
        avisos = [f"aviso: fora da busca: {', '.join(f'{n} {k}' for k, n in fora.items() if n)}"] if any(fora.values()) else []
        if parou:
            avisos.append("aviso: a busca parou no teto; peça uma subpasta ou um termo mais estreito.")
        return ResultadoOperacao(
            primeira_linha=res.primeira_linha,
            linhas=(*res.linhas, *avisos),
            dados={**(res.dados or {}), "fora_da_busca": fora, "parcial": parou},
        )


def atender(pedido: dict[str, Any]) -> ResultadoOperacao:
    """Executa uma operação sobre a pasta e devolve o resultado do verbo."""
    operacao = pedido["operacao"]
    campos = pedido["campos"]
    if operacao == "achar":
        return achar(campos["termo"], campos["declaradas"])
    raiz = _raiz_conferida(pedido["raiz"])
    if operacao == "validar":
        return validar(raiz)
    servico = _PastaSolta(raiz)
    pasta = campos["pasta"]
    if operacao == "listar":
        return servico.listar_arquivos(pasta, campos["caminho"])
    if operacao == "ler":
        return servico.ler_da_pasta(pasta, campos["caminho"], OpcoesLeituraArquivo(**campos["opcoes"]))
    if operacao == "procurar":
        return servico.procurar_na_pasta(pasta, OpcoesBuscaTexto(**campos["opcoes"]))
    if operacao == "gravar":
        return servico.gravar(pasta, None, campos["caminho"], campos["conteudo"], OpcoesGravacao(**campos["opcoes"]))
    if operacao == "retirar":
        return servico.retirar(pasta, None, campos["caminho"])
    raise ValueError(f"operação desconhecida: {operacao}")


def main() -> int:
    """Lê o pedido, atende e escreve a resposta; recusa do verbo também é resposta."""
    pedido = json.loads(sys.stdin.read())
    try:
        res = atender(pedido)
        resposta: dict[str, Any] = {
            "primeira_linha": res.primeira_linha,
            "linhas": list(res.linhas),
            "dados": res.dados or {},
        }
    except ErroDev as exc:
        resposta = {
            "erro": {
                "saida": exc.saida,
                "codigo": exc.codigo,
                "onde": exc.onde,
                "recebido": exc.recebido,
                "regra": exc.regra,
                "cura": exc.cura,
                "proximo": exc.proximo,
                "fatos": dict(exc.fatos),
            }
        }
    sys.stdout.write(json.dumps(resposta, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
