"""A mensagem e o ato publicar (regra 30 da F4269; decisões 5268, 5269, 5271 e 5274; t3 da S4335; S4355).

A forma é a da classe mensagem (referencias/classes/mensagem.md), que vem da micropublicação de Clark, Ciccarese e
Goble (2014) com dois campos a mais, o destinatário e o tipo:

  enunciado                 uma frase que se entende sozinha                                obrigatório
  quem                      a parte que disse                                               obrigatório
  destinatario              a chave de ficha de cada parte a quem a mensagem se dirige      obrigatório
  tipo-de-mensagem          um valor do dicionário tipo-de-mensagem                         obrigatório
  etiqueta                  a chave de cada ficha de que a mensagem trata
  apoio                     a chave de cada evidência, uma entrada por evidência
  cita                      onde a parte citada disse a frase
  responde-a                a mensagem anterior a que esta responde
  relacao-com-a-anterior    atualiza, corrige ou retrata
  sobre, ocorrido_em, correlacao   como no núcleo do evento (a sessão vem de PF_SESSAO quando falta)

O ato grava qualquer mensagem, sem ato nem campo por categoria: a lição, a preferência do dono, a premissa e a aresta
se distinguem pela forma, e não por rótulo. Recusa (exit 2) a sem enunciado, sem quem, sem destinatário, sem tipo, de
tipo fora do dicionário, de etiqueta ou destinatário que não é chave de ficha e de relação fora das três.

A mensagem mora no banco de eventos, esfera de negócio, família mensagem (decisão 5269; story 4355).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sys
import unicodedata
import urllib.error
import urllib.request
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

_LIB = Path(__file__).resolve().parents[1]
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from balde_guarda import (  # noqa: E402
    BALDES_COM_GUARDA_DE_TESTE,
    detectar_mencao_teste_texto,
    detectar_mencao_teste_valor,
)

DESTINO = "banco de eventos, esfera de negócio, família mensagem"
NAMESPACE_NEGOCIO = uuid.UUID("18e2a69a-4215-516c-8ee6-18dd0f185f62")
EVENTOS_API_PADRAO = "http://127.0.0.1:8111"
PRODUTOR_DA_FILA = "harness:fila"
RE_CHAVE_DE_FICHA = re.compile(r"^[a-z][a-z0-9_-]*:[a-z0-9][a-z0-9_.:/-]*$")
HTTP_ERRO_SERVIDOR = 500
ENUNCIADO_MAXIMO = 32768
TEXTO_MAXIMO = 512
# O dicionário tipo-de-mensagem da mensageria (decisão 5274).
TIPOS = ("afirmacao", "negativa", "pedido", "recusa", "contestacao", "decisao", "duvida", "handoff")
RELACOES = ("atualiza", "corrige", "retrata")
FORMA_CHAVE = "<classe>:<slug> ou <cadeira> (ex.: capacidade:busca, chapeu:busca, ia)"
ESQUEMA_JSON = (
    'JSON esperado: {"enunciado": "<frase>", "destinatario": "<classe>:<slug>" ou ["..."], '
    f'"tipo-de-mensagem": "{"|".join(TIPOS)}", '
    '"quem": "<cadeira>" (injetado pela sessão), '
    'opcionais: "etiqueta": "<classe>:<slug>" ou ["..."], "apoio": [...], "cita": "...", '
    f'"responde-a": "<chave>", "relacao-com-a-anterior": "{"|".join(RELACOES)}"'
    "}"
)


def _ajuda_chave(chaves: list[str]) -> str:
    sem_prefixo = [c for c in chaves if ":" not in c]
    dica = f"use chave de ficha na forma {FORMA_CHAVE}"
    if sem_prefixo:
        exemplos = ", ".join(f"capacidade:{c}" for c in sem_prefixo[:3])
        dica += f" (ex.: {exemplos})"
    return dica


class Recusada(ValueError):
    """A mensagem não cumpre a forma."""


class SemDestino(RuntimeError):
    """Nenhum destino de gravação, ou o fichário não respondeu para conferir as chaves."""


class BancoMudo(SemDestino):
    """O banco de eventos não respondeu ou falhou por dentro: o mesmo evento pode ser entregue depois."""


# --- o fichário: etiqueta e destinatário só valem como chave de uma ficha que existe ------------------------------

class FicharioFixtura:
    """PF_FICHARIO_FIXTURE: um JSON com a lista das chaves que existem (teste)."""

    def __init__(self, caminho: str | Path):
        self.caminho = Path(caminho)

    def existentes(self, chaves: list[str]) -> set[str]:
        try:
            todas = set(json.loads(self.caminho.read_text(encoding="utf-8")))
        except (OSError, ValueError) as erro:
            raise SemDestino(f"fichário de teste ilegível: {erro}") from None
        return {c for c in chaves if c in todas}


class FicharioCasa:
    """As fichas do fichário pelo leitor único (política 0012), só leitura."""

    def existentes(self, chaves: list[str]) -> set[str]:
        if not chaves:
            return set()
        import fichas_operacionais as fo

        try:
            return {c for c in dict.fromkeys(chaves) if c and fo.chave_existe(c)}
        except fo.LeitorIndisponivel as erro:
            raise SemDestino(f"o fichário não respondeu para conferir as chaves: {erro}") from None


def fichario_do_ambiente():
    fixtura = (os.environ.get("PF_FICHARIO_FIXTURE") or "").strip()
    return FicharioFixtura(fixtura) if fixtura else FicharioCasa()


# --- a mensagem ---------------------------------------------------------------------------------------------------

def _lista(valor) -> list:
    if valor is None or valor == "":
        return []
    return [valor] if isinstance(valor, str) else list(valor)


def _chaves(valor, campo: str) -> list[str]:
    lista = _lista(valor)
    if not all(isinstance(c, str) and c.strip() for c in lista):
        raise Recusada(f"{campo} é a chave de uma ficha, em texto")
    return [c.strip() for c in lista]


@dataclass
class Mensagem:
    enunciado: str
    quem: str
    destinatario: list
    tipo: str
    ocorrido_em: str = ""
    correlacao: str | None = None
    sobre: str | None = None
    etiqueta: list = field(default_factory=list)
    apoio: list = field(default_factory=list)
    cita: str | None = None
    responde_a: str | None = None
    relacao_com_a_anterior: str | None = None

    @classmethod
    def de_dict(cls, dado, *, sessao: str | None = None) -> "Mensagem":
        if not isinstance(dado, dict):
            raise Recusada(f"a mensagem é um objeto JSON · {ESQUEMA_JSON}")
        faltam = []
        enunciado = dado.get("enunciado")
        if not isinstance(enunciado, str) or not enunciado.strip():
            faltam.append("enunciado")
        quem = dado.get("quem")
        if not isinstance(quem, str) or not quem.strip():
            faltam.append("quem")
        destinatario = _chaves(dado.get("destinatario"), "destinatario")
        if not destinatario:
            faltam.append("destinatario")
        tipo = dado.get("tipo-de-mensagem")
        if not tipo:
            faltam.append("tipo-de-mensagem")
        if faltam:
            raise Recusada(f"mensagem sem {', '.join(faltam)} · {ESQUEMA_JSON}")
        if tipo not in TIPOS:
            raise Recusada(f"tipo-de-mensagem fora do dicionário ({', '.join(TIPOS)}): {tipo!r}")
        responde_a, relacao = dado.get("responde-a"), dado.get("relacao-com-a-anterior")
        if relacao is not None and relacao not in RELACOES:
            raise Recusada(f"relacao-com-a-anterior fora de {', '.join(RELACOES)}: {relacao!r}")
        if relacao and not responde_a:
            raise Recusada("relacao-com-a-anterior sem responde-a")
        return cls(
            enunciado=enunciado.strip(), quem=quem.strip(), destinatario=destinatario, tipo=tipo,
            ocorrido_em=str(dado.get("ocorrido_em") or datetime.now().astimezone().isoformat(timespec="seconds")),
            correlacao=dado.get("correlacao") or sessao or None, sobre=dado.get("sobre") or None,
            etiqueta=_chaves(dado.get("etiqueta"), "etiqueta"), apoio=_lista(dado.get("apoio")),
            cita=dado.get("cita") or None, responde_a=responde_a or None, relacao_com_a_anterior=relacao or None,
        )

    def conferir_fichas(self, fichario) -> None:
        """Etiqueta e destinatário só valem como chave de ficha que existe."""
        todas = sorted(set(self.etiqueta) | set(self.destinatario))
        existem = fichario.existentes(todas)
        sem_ficha_dest = sorted(set(self.destinatario) - existem)
        if sem_ficha_dest:
            raise Recusada(f"destinatário que não é chave de ficha: {', '.join(sem_ficha_dest)} · {_ajuda_chave(sem_ficha_dest)}")
        sem_ficha_etq = sorted(set(self.etiqueta) - existem)
        if sem_ficha_etq:
            raise Recusada(f"etiqueta que não é chave de ficha: {', '.join(sem_ficha_etq)} · {_ajuda_chave(sem_ficha_etq)}")

    def chave(self) -> str:
        """A mesma frase, da mesma parte, ao mesmo destinatário, do mesmo tipo e na mesma sessão não grava duas vezes."""
        base = json.dumps([self.enunciado, self.quem, sorted(self.destinatario), self.tipo, self.correlacao,
                           sorted(self.etiqueta)], ensure_ascii=False)
        return hashlib.sha256(base.encode("utf-8")).hexdigest()

    def linha(self) -> dict:
        return {"chave": self.chave(), "enunciado": self.enunciado, "quem": self.quem,
                "destinatario": self.destinatario, "tipo-de-mensagem": self.tipo,
                "ocorrido_em": self.ocorrido_em, "correlacao": self.correlacao, "sobre": self.sobre,
                "etiqueta": self.etiqueta, "apoio": self.apoio, "cita": self.cita,
                "responde-a": self.responde_a, "relacao-com-a-anterior": self.relacao_com_a_anterior}


# --- o destino ----------------------------------------------------------------------------------------------------

class GravadorArquivo:
    """Ensaio fora do banco de eventos: um JSONL só de acréscimo, que não duplica pela chave."""

    def __init__(self, caminho: str | Path):
        self.caminho = Path(caminho)

    def _gravadas(self) -> set[str]:
        try:
            texto = self.caminho.read_text(encoding="utf-8")
        except FileNotFoundError:
            return set()
        return {json.loads(l)["chave"] for l in texto.splitlines() if l.strip()}

    def gravar(self, msg: Mensagem) -> bool:
        linha = msg.linha()
        if linha["chave"] in self._gravadas():
            return False
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        with open(self.caminho, "a", encoding="utf-8") as f:
            f.write(json.dumps(linha, ensure_ascii=False) + "\n")
        return True


def _ts_utc(valor: str) -> str:
    d = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def nova_origem_da_fila(cadeira: str, agora: datetime) -> str:
    """A origem de um evento novo do produtor `harness:fila`. O `evento_id` sai dela, e por isso o reenvio não duplica."""
    carimbo = agora.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"fila:{carimbo}-{cadeira}-{secrets.token_hex(4)}"


def _formatar_recusados(recusados) -> str:
    if not isinstance(recusados, list) or not recusados:
        return ""
    partes: list[str] = []
    for item in recusados:
        if not isinstance(item, dict):
            partes.append(str(item))
            continue
        indice = item.get("indice")
        prefixo = f"[{indice}] " if indice is not None else ""
        motivo = str(item.get("motivo") or "").strip()
        campo = str(item.get("campo") or "").strip()
        det = str(item.get("detalhe") or "").strip()
        cab = motivo
        if campo:
            cab = f"{cab} ({campo})" if cab else f"({campo})"
        if cab and det:
            partes.append(f"{prefixo}{cab}: {det}")
        elif cab or det:
            partes.append(f"{prefixo}{cab or det}")
    return "; ".join(partes)


class GravadorEventos:
    """Grava a mensagem pela rota POST /eventos/mensagem do banco de eventos (#4355)."""

    def __init__(self, url: str = EVENTOS_API_PADRAO, token: str = "", timeout: float = 15.0):
        self.url = url.rstrip("/")
        self.token = token.strip()
        self.timeout = timeout

    def evento_de(
        self,
        msg: Mensagem,
        *,
        produtor: str = "descansar-publicar",
        origem: str | None = None,
        payload: dict | None = None,
    ) -> dict:
        origem_efetiva = origem or msg.chave()
        ev = {
            "evento_id": str(uuid.uuid5(NAMESPACE_NEGOCIO, f"mensagem|{origem_efetiva}")),
            "ts": _ts_utc(msg.ocorrido_em),
            "produtor": produtor,
            "origem": origem_efetiva,
            "enunciado": msg.enunciado,
            "quem": msg.quem,
            "tipo_de_mensagem": msg.tipo,
            "sobre": msg.sobre or msg.destinatario[0],
            "destinatarios": list(msg.destinatario),
            "etiquetas": list(msg.etiqueta),
            "apoios": list(msg.apoio),
        }
        for chave_ev, valor in (
            ("correlacao", msg.correlacao),
            ("cita", msg.cita),
            ("responde_a", msg.responde_a),
            ("relacao_com_a_anterior", msg.relacao_com_a_anterior),
        ):
            if valor is not None:
                ev[chave_ev] = valor
        if payload is not None:
            ev["payload"] = payload
        return ev

    def gravar(
        self,
        msg: Mensagem,
        *,
        produtor: str = "descansar-publicar",
        origem: str | None = None,
        payload: dict | None = None,
    ) -> bool:
        if not self.token:
            raise SemDestino("sem token da esfera de negócio (EVENTOS_NEGOCIO_TOKEN)")
        ev = self.evento_de(msg, produtor=produtor, origem=origem, payload=payload)
        corpo = json.dumps({"eventos": [ev]}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.url}/eventos/mensagem",
            data=corpo,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                dado = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as erro:
            try:
                detalhe = json.loads(erro.read().decode("utf-8"))
            except (OSError, ValueError):
                detalhe = {}
            msg_erro = detalhe.get("detalhe") or str(erro)
            if erro.code in (409, 422):
                tipo_erro = str(detalhe.get("tipo", erro.code))
                recusados_txt = _formatar_recusados(detalhe.get("recusados"))
                if recusados_txt:
                    msg_erro = f"{msg_erro} — recusados: {recusados_txt}"
                texto_busca = f"{tipo_erro} {msg_erro}".lower()
                complemento = ""
                if "etiqueta" in texto_busca and msg.etiqueta:
                    complemento = f" · {_ajuda_chave(msg.etiqueta)}"
                elif "destinat" in texto_busca and msg.destinatario:
                    complemento = f" · {_ajuda_chave(msg.destinatario)}"
                raise Recusada(f"{tipo_erro}: {msg_erro}{complemento}") from None
            falha = BancoMudo if erro.code >= HTTP_ERRO_SERVIDOR else SemDestino
            raise falha(f"banco de eventos respondeu {erro.code}: {msg_erro}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as erro:
            raise BancoMudo(f"banco de eventos mudo ({self.url}): {erro}") from None
        return ev["evento_id"] in dado.get("inseridos", [])


def _token_da_instancia() -> str:
    inst = Path(os.environ.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa")
    caminho = inst / "segredos" / "eventos" / "EVENTOS_NEGOCIO_TOKEN"
    try:
        return caminho.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def resolver_eventos_api() -> tuple[str, str]:
    """Devolve `(url, token)` da rota da esfera de negócio do banco de eventos."""
    token = (os.environ.get("EVENTOS_NEGOCIO_TOKEN") or "").strip() or _token_da_instancia()
    url = (os.environ.get("EVENTOS_API_URL") or "").strip()
    if not token:
        if url:
            raise SemDestino("sem token da esfera de negócio (EVENTOS_NEGOCIO_TOKEN)")
        raise SemDestino(
            f"sem destino para a mensagem: defina EVENTOS_NEGOCIO_TOKEN ou forneça "
            f"$PLATAFIRMA_INSTANCIA/segredos/eventos/EVENTOS_NEGOCIO_TOKEN para gravar no {DESTINO}"
        )
    return url or EVENTOS_API_PADRAO, token


def gravador_do_ambiente():
    arquivo = (os.environ.get("PF_MENSAGEM_ARQUIVO") or "").strip()
    if arquivo:
        return GravadorArquivo(arquivo)
    url, token = resolver_eventos_api()
    return GravadorEventos(url=url, token=token)


def publicar(
    dado, gravador=None, fichario=None, *, sessao: str | None = None, cadeira: str | None = None
) -> tuple[Mensagem, bool]:
    """Confere a forma e as chaves de ficha e grava. Devolve a mensagem e se gravou (False: a chave já estava)."""
    if cadeira and isinstance(dado, dict):
        dado = {**dado, "quem": cadeira}
    msg = Mensagem.de_dict(dado, sessao=sessao)
    alvo = gravador or gravador_do_ambiente()
    if fichario is not None or (os.environ.get("PF_FICHARIO_FIXTURE") or "").strip() or not isinstance(alvo, GravadorEventos):
        msg.conferir_fichas(fichario or fichario_do_ambiente())
    return msg, alvo.gravar(msg)


# --- triagem e preparo de observações para os seis baldes de entrega pequena (#4958) ------------------------------

BALDES_DECLARADOS: tuple[str, ...] = (
    "interfaces",
    "processo",
    "ontologia",
    "delegacoes",
    "debito-tecnico",
    "achado",
)
BALDES_TRIAGEM: tuple[str, ...] = BALDES_DECLARADOS

_RE_DATA_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RE_REPO_RAIO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_RE_RAIO_ACHADO = re.compile(r"^[a-z0-9][a-z0-9._-]*@\S+$")
_RE_STACK = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
_RAIO_MAX_ITENS = 64
_RAIO_ITEM_MAX = 1000

_TABELA_CLASSE_BALDE: dict[str, str] = {
    "verbo": "interfaces",
    "interface-de-verbo": "interfaces",
    "interface-verbo": "interfaces",
    "gatilho": "interfaces",
    "descricao-de-ferramenta": "interfaces",
    "descricao-ferramenta": "interfaces",
    "instrucao": "processo",
    "procedimento": "processo",
    "missao": "processo",
    "classe": "ontologia",
    "ficha": "ontologia",
    "conceito": "ontologia",
    "obra": "ontologia",
    "termo-sem-ficha": "ontologia",
    "termo-ausente": "ontologia",
    "delegacao": "delegacoes",
    "componente": "debito-tecnico",
    "caminho-de-repositorio": "debito-tecnico",
    "caminho-repositorio": "debito-tecnico",
    "repositorio": "debito-tecnico",
    "stack": "debito-tecnico",
    "servico": "debito-tecnico",
    "segredo": "achado",
    "perimetro": "achado",
    "politica-de-seguranca": "achado",
    "politica-seguranca": "achado",
}

# A forma destes campos quem confere é o contrato do balde, pelo verbo fila; aqui só se diz quais ler.
# Sem a classificação a linha não se junta a nenhum lote, e o contrato do balde a recusa.
_CLASSIFICACAO: tuple[str, ...] = ("capacidade", "produto", "conserto")

_CAMPOS_DADOS_OBRIGATORIOS: dict[str, tuple[str, ...]] = {
    "interfaces": ("interface", "contrato_ferido", *_CLASSIFICACAO),
    "processo": ("processo", "regra_ferida", *_CLASSIFICACAO),
    "ontologia": ("alvo", "regra_ferida", *_CLASSIFICACAO),
    "delegacoes": ("delegacao", "falha_observada", *_CLASSIFICACAO),
    "debito-tecnico": ("raio", "stack", *_CLASSIFICACAO),
    "achado": ("raio", "stack", "gravidade", "controle", *_CLASSIFICACAO),
}

_CAMPOS_DADOS_OPCIONAIS: dict[str, tuple[str, ...]] = {
    "interfaces": ("localidade",),
    "processo": ("localidade",),
    "ontologia": ("classe_tocada", "gravidade", "localidade"),
    "delegacoes": ("localidade",),
    "debito-tecnico": (),
    "achado": (),
}

# Quem registra já vai no autor do item; o campo que ainda chega se descarta, sem recusar a observação.
_CAMPOS_DADOS_DESCARTADOS: frozenset[str] = frozenset({"cadeira"})

_CAMPOS_DADOS_LISTA_TEXTO: dict[str, frozenset[str]] = {
    "debito-tecnico": frozenset({"raio"}),
    "achado": frozenset({"raio"}),
}

_ALIASES_CAMPOS_DADOS: dict[str, tuple[str, ...]] = {
    "raio": ("raio", "raios"),
}

ValorDadoBalde = str | tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ObservacaoBaldeDeclarado:
    """Observação normalizada para escrita via `fila enviar balde <slug>`."""

    slug: str
    texto: str
    medido_em: str
    onde: str
    esperado: str
    dados: dict[str, ValorDadoBalde]
    chave: str | None = None
    etiquetas: tuple[str, ...] = ()
    apoios: tuple[str, ...] = ()
    causa: str | None = None


def _normalizar_rotulo_classe(texto: str) -> str:
    sem_acento = "".join(
        ch for ch in unicodedata.normalize("NFKD", texto.strip().lower()) if not unicodedata.combining(ch)
    )
    return re.sub(r"[\s_-]+", "-", sem_acento).strip("-")


def _eh_raio_valido(valor: str) -> bool:
    repo, sep, caminho = valor.partition("@")
    if not sep or "@" in caminho:
        return False
    return bool(_RE_REPO_RAIO.match(repo) and caminho and not any(ch.isspace() for ch in caminho))


def _campo_texto(dado: Mapping[str, Any], *chaves: str, nome: str) -> str | None:
    for chave in chaves:
        if chave not in dado or dado[chave] is None:
            continue
        valor = dado[chave]
        if not isinstance(valor, str):
            raise Recusada(f"campo '{nome}' deve ser texto")
        limpo = valor.strip()
        if limpo:
            return limpo
    return None


def _campo_lista_texto(dado: Mapping[str, Any], *chaves: str, nome: str) -> tuple[str, ...]:
    for chave in chaves:
        if chave not in dado or dado[chave] is None:
            continue
        valor = dado[chave]
        if isinstance(valor, str):
            limpo = valor.strip()
            return (limpo,) if limpo else ()
        if not isinstance(valor, (list, tuple)):
            raise Recusada(f"campo '{nome}' deve ser texto ou lista de textos")
        itens: list[str] = []
        for item in valor:
            if not isinstance(item, str) or not item.strip():
                raise Recusada(f"campo '{nome}' deve conter apenas textos não vazios")
            itens.append(item.strip())
        return tuple(itens)
    return ()


def _validar_medido_em(valor: str) -> str:
    if not _RE_DATA_ISO.match(valor):
        raise Recusada(f"medido_em inválido ({valor!r}): use o formato AAAA-MM-DD")
    try:
        date.fromisoformat(valor)
    except ValueError:
        raise Recusada(f"medido_em inexistente no calendário ({valor!r})") from None
    return valor


def _normalizar_lista_dado(valor: Any, nome: str) -> tuple[str, ...]:
    if isinstance(valor, str):
        limpo = valor.strip()
        return (limpo,) if limpo else ()
    if not isinstance(valor, (list, tuple)):
        raise Recusada(f"valor de 'dados.{nome}' deve ser texto ou lista de textos")
    itens: list[str] = []
    for item in valor:
        if not isinstance(item, str) or not item.strip():
            raise Recusada(f"valor de 'dados.{nome}' deve conter apenas textos não vazios")
        itens.append(item.strip())
    return tuple(dict.fromkeys(itens))


def _copiar_mapa_dados(
    bruto: Any, *, campos_lista: frozenset[str] = frozenset()
) -> dict[str, ValorDadoBalde]:
    if bruto is None:
        return {}
    if not isinstance(bruto, Mapping):
        raise Recusada("campo 'dados' deve ser objeto JSON")
    dados: dict[str, ValorDadoBalde] = {}
    for chave, valor in bruto.items():
        if not isinstance(chave, str) or not chave.strip() or "=" in chave:
            raise Recusada("campo 'dados' exige chaves em texto não vazio sem '='")
        nome = chave.strip()
        if valor is None or nome in _CAMPOS_DADOS_DESCARTADOS:
            continue
        if nome in campos_lista or isinstance(valor, (list, tuple)):
            itens = _normalizar_lista_dado(valor, nome)
            if itens:
                dados[nome] = itens
            continue
        if isinstance(valor, bool) or not isinstance(valor, (str, int, float)):
            raise Recusada(f"valor de 'dados.{nome}' deve ser texto, número ou lista de textos")
        texto = str(valor).strip()
        if texto:
            dados[nome] = texto
    return dados


def _extrair_dados_balde(dado: Mapping[str, Any], slug: str) -> dict[str, ValorDadoBalde]:
    campos_lista = _CAMPOS_DADOS_LISTA_TEXTO.get(slug, frozenset())
    dados = _copiar_mapa_dados(dado.get("dados"), campos_lista=campos_lista)
    for campo in _CAMPOS_DADOS_OBRIGATORIOS[slug] + _CAMPOS_DADOS_OPCIONAIS[slug]:
        if campo in dados:
            continue
        chaves = _ALIASES_CAMPOS_DADOS.get(campo, (campo, campo.replace("_", "-")))
        itens = tuple(dict.fromkeys(_campo_lista_texto(dado, *chaves, nome=campo)))
        if itens:
            dados[campo] = itens if campo in campos_lista or len(itens) > 1 else itens[0]
    return dados


def _validar_dados_balde(slug: str, dados: Mapping[str, ValorDadoBalde]) -> None:
    if slug not in ("debito-tecnico", "achado"):
        return
    raios = dados.get("raio")
    if isinstance(raios, tuple):
        if len(raios) > _RAIO_MAX_ITENS:
            raise Recusada(f"campo 'raio' em balde '{slug}' aceita no máximo {_RAIO_MAX_ITENS} itens")
        invalidos = [
            r
            for r in raios
            if len(r) > _RAIO_ITEM_MAX
            or not _eh_raio_valido(r)
            or (slug == "achado" and not _RE_RAIO_ACHADO.fullmatch(r))
        ]
        if invalidos:
            detalhe = "com repositório em minúsculas " if slug == "achado" else ""
            raise Recusada(
                f"raio fora do formato <repo>@<caminho> {detalhe}em balde '{slug}': {', '.join(invalidos)}"
            )
    stack = dados.get("stack")
    if isinstance(stack, str) and not _RE_STACK.fullmatch(stack):
        raise Recusada(
            f"stack inválido em balde '{slug}' ({stack!r}): use ^[a-z][a-z0-9-]{{0,63}}$"
        )


def classificar_classe_afetada(valor: Any) -> str | None:
    """Classifica a classe afetada em um dos seis baldes de entrega pequena.

    Normaliza acentos, espaços, hífens e sublinhados, aceita prefixo `<classe>:<slug>`
    e caminho `<repo>@<caminho>`. Devolve `None` quando o valor está ausente, vazio,
    não é texto ou cai fora das seis famílias da tabela de triagem.
    """
    if not isinstance(valor, str):
        return None
    bruto = valor.strip()
    if not bruto:
        return None
    if _eh_raio_valido(bruto):
        return "debito-tecnico"
    candidato = bruto.split(":", 1)[0] if ":" in bruto else bruto
    return _TABELA_CLASSE_BALDE.get(_normalizar_rotulo_classe(candidato))


def _normalizar_balde_declarado(dado: Mapping[str, Any], slug: str) -> ObservacaoBaldeDeclarado:
    texto = _campo_texto(dado, "texto", "enunciado", nome="texto")
    medido_em = _campo_texto(dado, "medido_em", "medido-em", nome="medido_em")
    onde = _campo_texto(dado, "onde", "evidencia", nome="onde")
    esperado = _campo_texto(dado, "esperado", nome="esperado")
    dados = _extrair_dados_balde(dado, slug)
    etiquetas = _campo_lista_texto(dado, "etiquetas", "etiqueta", nome="etiquetas")
    apoios = _campo_lista_texto(dado, "apoios", "apoio", nome="apoios")

    achado_teste = None if slug not in BALDES_COM_GUARDA_DE_TESTE else detectar_mencao_teste_valor(
        {
            "texto": texto,
            "onde": onde,
            "esperado": esperado,
            "dados": dados,
            "etiquetas": etiquetas,
            "apoios": apoios,
        },
        "",
    )
    if achado_teste is not None:
        campo, termo = achado_teste
        raise Recusada(
            f"coleta em balde '{slug}' proibida: menciona a possibilidade de testes "
            f"(campo {campo}, trecho {termo!r})"
        )

    faltam = [
        nome
        for nome, val in (("texto", texto), ("medido_em", medido_em), ("onde", onde), ("esperado", esperado))
        if not val
    ]
    for campo in _CAMPOS_DADOS_OBRIGATORIOS[slug]:
        if not dados.get(campo):
            faltam.append(campo)
    if faltam or texto is None or medido_em is None or onde is None or esperado is None:
        raise Recusada(f"observação para balde '{slug}' sem {', '.join(faltam)}")

    _validar_medido_em(medido_em)
    _validar_dados_balde(slug, dados)

    return ObservacaoBaldeDeclarado(
        slug=slug,
        texto=texto,
        medido_em=medido_em,
        onde=onde,
        esperado=esperado,
        dados=dados,
        chave=_campo_texto(dado, "chave", nome="chave"),
        etiquetas=etiquetas,
        apoios=apoios,
        causa=_campo_texto(dado, "causa", nome="causa"),
    )


def normalizar_observacao_balde(
    dado: Any,
) -> ObservacaoBaldeDeclarado | None:
    """Valida e prepara uma observação de desconformidade destinada a um dos seis baldes.

    Devolve `None` quando o registro não traz `classe_afetada` (ou `classe-afetada`)
    mapeada na tabela de triagem, deixando a observação seguir no fluxo comum de
    mensagens. Levanta `Recusada` quando menciona a possibilidade de testes num balde com a
    guarda de teste (o de débito técnico), falta campo
    obrigatório, o tipo diverge, `medido_em` não é data `AAAA-MM-DD` real, o raio diverge
    de `<repo>@<caminho>` ou `stack` não cumpre o padrão do contrato do balde.
    """
    if not isinstance(dado, Mapping):
        return None
    classe_bruta = dado.get("classe_afetada")
    if classe_bruta is None or (isinstance(classe_bruta, str) and not classe_bruta.strip()):
        classe_bruta = dado.get("classe-afetada")
    destino = classificar_classe_afetada(classe_bruta)
    if destino is None:
        return None
    if destino in BALDES_COM_GUARDA_DE_TESTE and isinstance(classe_bruta, str):
        termo_classe = detectar_mencao_teste_texto(classe_bruta)
        if termo_classe is not None:
            raise Recusada(
                f"coleta em balde proibida: classe_afetada menciona testes (trecho {termo_classe!r})"
            )
    return _normalizar_balde_declarado(dado, destino)
