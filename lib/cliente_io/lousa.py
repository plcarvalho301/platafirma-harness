"""lousa.py — cliente local stdlib pura da memória de trabalho (Valkey msg-mem) (#4515.t3).

Atende `mesa`, `repo`, `tarefas` e `descanso` em `stack:verbos` sem importar `postura` nem
`abertura` de `platafirma-porta`.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Protocol, runtime_checkable

_LIB = Path(__file__).resolve().parents[1]
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

PRAZO_S = 4 * 3600
PRAZO_ITEM_LOUSA_S = 48 * 3600
ENTIDADES = ("postura", "ritual", "cenario")
SITUACOES_TRABALHO = frozenset({"em_curso", "guardado"})
TETO_CORPO_CHARS = 6000
TETO_RASCUNHO_BYTES = 256 * 1024
LIMITE_PEDIDOS_RASCUNHO = 20
CHAVE_RASCUNHOS_TRABALHOS = "lousa:rascunhos:trabalhos"
_RE_NOME_RASCUNHO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_RE_TRABALHO_RASCUNHO = re.compile(r"^(?:card:[0-9]+|(?:turno|sessao):[A-Za-z0-9][A-Za-z0-9._:-]{0,119})$")
_RE_TRABALHO_SOLTO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_CAMPOS_MIN_CABECALHO = 3
_ARGS_GRAVAR_SESSAO = 3
_RE_ISO_VALIDO = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
ESTADOS_TERMINAIS = frozenset(
    {
        "entregue",
        "recusada",
        "cancelada",
        "englobada",
        "encerrada",
        "resolvido",
        "descartada",
    }
)

LeitorDeEstadoDeCard = Callable[[Iterable[str], list[str] | None], Mapping[str, object]]


class Fora(Exception):
    """A memória de trabalho não respondeu."""


class _ErroRESP2(Exception):
    """Resposta de erro `-...` devolvida pelo servidor Valkey em protocolo RESP2."""


class TipoIncompativel(Exception):
    """Chave na memória de trabalho tem tipo diferente do esperado pela operação (WRONGTYPE)."""

    def __init__(
        self,
        chave: str,
        *,
        tipo_encontrado: str,
        tipo_esperado: str,
        origem: str = "",
    ) -> None:
        self.chave = chave
        self.tipo_encontrado = tipo_encontrado
        self.tipo_esperado = tipo_esperado
        self.origem = origem
        origem_txt = f" ({origem})" if origem else ""
        super().__init__(
            f"chave {chave!r} tem tipo {tipo_encontrado!r}, esperado {tipo_esperado!r}{origem_txt}"
        )


_TIPO_ESPERADO_POR_COMANDO: dict[str, str] = {
    "GET": "string",
    "SET": "string",
    "GETSET": "string",
    "APPEND": "string",
    "STRLEN": "string",
    "INCR": "string",
    "DECR": "string",
    "HGET": "hash",
    "HSET": "hash",
    "HGETALL": "hash",
    "HDEL": "hash",
    "HEXISTS": "hash",
    "HKEYS": "hash",
    "HVALS": "hash",
    "HLEN": "hash",
    "SADD": "set",
    "SREM": "set",
    "SMEMBERS": "set",
    "SISMEMBER": "set",
    "SCARD": "set",
    "LPUSH": "list",
    "RPUSH": "list",
    "LRANGE": "list",
    "LLEN": "list",
    "ZADD": "zset",
    "ZRANGE": "zset",
}


class OcasiaoAusente(ValueError):
    """Tentativa de guardar trabalho na lousa sem ocasião de voltar."""


class CorpoExcedido(ValueError):
    """Corpo do item excede o teto permitido na escrita."""


class CaminhoRecusado(ValueError):
    """Trabalho ou nome de rascunho contém caminho físico ou forma inválida."""


class ConflitoDeVersao(ValueError):
    """Escrita ou remoção de rascunho com versão ausente ou divergente da vigente."""

    def __init__(
        self,
        trabalho: str,
        nome: str,
        *,
        versao_atual: str | None,
        versao_informada: str | None,
    ) -> None:
        self.trabalho = trabalho
        self.nome = nome
        self.versao_atual = versao_atual
        self.versao_informada = versao_informada
        super().__init__(
            f"conflito de versão em {trabalho}/{nome}: informada={versao_informada!r}, atual={versao_atual!r}"
        )


class RascunhoInexistente(LookupError):
    """Rascunho solicitado não existe na memória de trabalho."""

    def __init__(self, trabalho: str, nome: str) -> None:
        self.trabalho = trabalho
        self.nome = nome
        super().__init__(f"rascunho inexistente: {trabalho}/{nome}")


class PedidoDivergente(ValueError):
    """Mesmo --pedido repetido com conteúdo de SHA-256 diferente."""

    def __init__(self, trabalho: str, nome: str, pedido: str) -> None:
        self.trabalho = trabalho
        self.nome = nome
        self.pedido = pedido
        super().__init__(f"--pedido {pedido!r} já usado em {trabalho}/{nome} com outro conteúdo")


class RascunhoExcedido(ValueError):
    """Conteúdo do rascunho excede o teto de 256 KiB."""


def _contem_caminho_proibido(valor: str) -> bool:
    if not valor:
        return True
    if any(tok in valor for tok in ("/", "\\", "..", "~")):
        return True
    return valor.startswith("platafirma-")


def chave_rascunhos_trabalho(trabalho: str) -> str:
    """Chave Valkey do hash de rascunhos pertencentes a `<trabalho>`."""
    return f"lousa:rascunho:{trabalho}"


def normalizar_trabalho_rascunho(trabalho: int | str) -> str:
    """Normaliza `<trabalho>` para `card:<N>`, `turno:<id>` ou `sessao:<id>` recusando caminho físico."""
    bruto = str(trabalho or "").strip()
    if _contem_caminho_proibido(bruto):
        raise CaminhoRecusado(f"trabalho inválido para rascunho: {bruto!r}")
    if bruto.lstrip("#").isdigit():
        return f"card:{bruto.lstrip('#')}"
    if bruto.startswith("card:"):
        num = bruto[5:].lstrip("#").strip()
        if num.isdigit():
            return f"card:{num}"
        raise CaminhoRecusado(f"trabalho inválido para rascunho: {bruto!r}")
    if bruto.startswith(("turno:", "sessao:")):
        if _RE_TRABALHO_RASCUNHO.match(bruto):
            return bruto
        raise CaminhoRecusado(f"trabalho inválido para rascunho: {bruto!r}")
    if ":" in bruto or not _RE_TRABALHO_SOLTO.match(bruto):
        raise CaminhoRecusado(f"trabalho inválido para rascunho: {bruto!r}")
    return f"turno:{bruto}"


def validar_nome_rascunho(nome: str) -> str:
    """Valida `<nome>` lógico de rascunho recusando caminho físico."""
    limpo = str(nome or "").strip()
    if _contem_caminho_proibido(limpo) or not _RE_NOME_RASCUNHO.match(limpo):
        raise CaminhoRecusado(f"nome inválido para rascunho: {limpo!r}")
    return limpo


def validar_teto_rascunho(conteudo: str, *, teto_bytes: int = TETO_RASCUNHO_BYTES) -> None:
    """Garante que o conteúdo do rascunho não ultrapasse 256 KiB em UTF-8."""
    tamanho = len(conteudo.encode("utf-8"))
    if tamanho > teto_bytes:
        raise RascunhoExcedido(
            f"rascunho excede o teto da memória de trabalho ({tamanho}/{teto_bytes} bytes)"
        )


@dataclass(frozen=True)
class RascunhoDeTrabalho:
    """Rascunho efêmero guardado na memória de trabalho sob `<trabalho>/<nome>`."""

    trabalho: str
    nome: str
    conteudo: str
    versao: str
    autor_cadeira: str
    autor_sessao: str
    criado_em: str
    atualizado_em: str
    sha256: str
    pedidos: tuple[tuple[str, str, str], ...] = ()

    @property
    def chave(self) -> str:
        return f"{self.trabalho}/{self.nome}"

    def mapa_pedidos(self) -> dict[str, tuple[str, str]]:
        return {pid: (dig, ver) for pid, dig, ver in self.pedidos}

    def como_dict(self, *, incluir_conteudo: bool = True, incluir_pedidos: bool = False) -> dict[str, Any]:
        dado: dict[str, Any] = {
            "chave": self.chave,
            "trabalho": self.trabalho,
            "nome": self.nome,
            "versao": self.versao,
            "autor_cadeira": self.autor_cadeira,
            "autor_sessao": self.autor_sessao,
            "criado_em": self.criado_em,
            "atualizado_em": self.atualizado_em,
            "sha256": self.sha256,
        }
        if incluir_conteudo:
            dado["conteudo"] = self.conteudo
        if incluir_pedidos:
            dado["pedidos"] = [
                {"pedido": pid, "sha256": dig, "versao": ver} for pid, dig, ver in self.pedidos
            ]
        return dado

    @classmethod
    def de_dict(cls, dado: Mapping[str, Any]) -> RascunhoDeTrabalho:
        pedidos_raw = dado.get("pedidos")
        pedidos: list[tuple[str, str, str]] = []
        if isinstance(pedidos_raw, list):
            for item in pedidos_raw:
                if isinstance(item, Mapping) and item.get("pedido"):
                    pedidos.append(
                        (str(item["pedido"]), str(item.get("sha256") or ""), str(item.get("versao") or ""))
                    )
        conteudo = str(dado.get("conteudo") or "")
        return cls(
            trabalho=str(dado.get("trabalho") or ""),
            nome=str(dado.get("nome") or ""),
            conteudo=conteudo,
            versao=str(dado.get("versao") or ""),
            autor_cadeira=str(dado.get("autor_cadeira") or ""),
            autor_sessao=str(dado.get("autor_sessao") or ""),
            criado_em=str(dado.get("criado_em") or ""),
            atualizado_em=str(dado.get("atualizado_em") or ""),
            sha256=str(dado.get("sha256") or hashlib.sha256(conteudo.encode("utf-8")).hexdigest()),
            pedidos=tuple(pedidos[-LIMITE_PEDIDOS_RASCUNHO:]),
        )


@dataclass(frozen=True)
class ResultadoGravacaoRascunho:
    """Resultado de gravação de rascunho na memória de trabalho."""

    rascunho: RascunhoDeTrabalho
    ja_gravado: bool = False
    criado: bool = False


@runtime_checkable
class LousaDeRascunho(Protocol):
    """Protocolo da camada de rascunho na memória de trabalho."""

    def gravar_rascunho(
        self,
        trabalho: str,
        nome: str,
        conteudo: str,
        *,
        autor_cadeira: str,
        autor_sessao: str,
        versao: str | None = None,
        pedido: str | None = None,
    ) -> ResultadoGravacaoRascunho: ...
    def ler_rascunho(self, trabalho: str, nome: str) -> RascunhoDeTrabalho | None: ...
    def listar_rascunhos(self, trabalho: str | None = None) -> list[RascunhoDeTrabalho]: ...
    def apagar_rascunho(self, trabalho: str, nome: str, *, versao: str) -> bool: ...
    def apagar_rascunhos_trabalho(self, trabalho: str) -> int: ...


def _aplicar_escrita_rascunho(
    existente: RascunhoDeTrabalho | None,
    *,
    trabalho: str,
    nome: str,
    conteudo: str,
    autor_cadeira: str,
    autor_sessao: str,
    versao: str | None,
    pedido: str | None,
) -> ResultadoGravacaoRascunho:
    validar_teto_rascunho(conteudo)
    digest = hashlib.sha256(conteudo.encode("utf-8")).hexdigest()
    pedido_limpo = (pedido or "").strip() or None
    versao_limpa = (versao or "").strip() or None

    if existente is not None:
        if pedido_limpo:
            registro = existente.mapa_pedidos().get(pedido_limpo)
            if registro is not None:
                dig_prev, ver_prev = registro
                if dig_prev == digest:
                    return ResultadoGravacaoRascunho(
                        rascunho=RascunhoDeTrabalho(
                            trabalho=existente.trabalho,
                            nome=existente.nome,
                            conteudo=existente.conteudo,
                            versao=ver_prev or existente.versao,
                            autor_cadeira=existente.autor_cadeira,
                            autor_sessao=existente.autor_sessao,
                            criado_em=existente.criado_em,
                            atualizado_em=existente.atualizado_em,
                            sha256=existente.sha256,
                            pedidos=existente.pedidos,
                        ),
                        ja_gravado=True,
                        criado=False,
                    )
                raise PedidoDivergente(trabalho, nome, pedido_limpo)
        if versao_limpa is None or versao_limpa != existente.versao:
            raise ConflitoDeVersao(
                trabalho, nome, versao_atual=existente.versao, versao_informada=versao_limpa
            )
    elif versao_limpa is not None:
        raise ConflitoDeVersao(trabalho, nome, versao_atual=None, versao_informada=versao_limpa)

    agora = agora_iso()
    nova_versao = f"v-{uuid.uuid4().hex[:12]}"
    pedidos_lista = list(existente.pedidos) if existente is not None else []
    if pedido_limpo:
        pedidos_lista = [item for item in pedidos_lista if item[0] != pedido_limpo]
        pedidos_lista.append((pedido_limpo, digest, nova_versao))
        pedidos_lista = pedidos_lista[-LIMITE_PEDIDOS_RASCUNHO:]
    novo = RascunhoDeTrabalho(
        trabalho=trabalho,
        nome=nome,
        conteudo=conteudo,
        versao=nova_versao,
        autor_cadeira=autor_cadeira.strip() or "sessao",
        autor_sessao=autor_sessao.strip() or "-",
        criado_em=existente.criado_em if existente is not None else agora,
        atualizado_em=agora,
        sha256=digest,
        pedidos=tuple(pedidos_lista),
    )
    return ResultadoGravacaoRascunho(rascunho=novo, ja_gravado=False, criado=(existente is None))


def _ordenar_rascunhos(itens: Iterable[RascunhoDeTrabalho]) -> list[RascunhoDeTrabalho]:
    return sorted(itens, key=lambda r: (r.trabalho, r.nome))


def validar_teto_corpo(corpo: str, *, teto: int = TETO_CORPO_CHARS) -> None:
    if len(corpo) > teto:
        raise CorpoExcedido(
            f"corpo excede o teto da lousa ({len(corpo)}/{teto} caracteres): "
            "apague o que venceu antes de gravar"
        )


@dataclass(frozen=True)
class EdicaoDeCorpo:
    anexar: str | None = None
    antes: str | None = None
    depois: str | None = None
    substituir: str | None = None
    limpar: bool = False
    todos: bool = False


def _anexar_corpo(atual: str, trecho: str) -> str:
    if not atual:
        return trecho
    if atual.endswith("\n") or trecho.startswith("\n"):
        return atual + trecho
    return f"{atual}\n{trecho}"


def _trocar_trecho_corpo(atual: str, antes: str, depois: str | None, *, todos: bool) -> str:
    if not antes:
        raise ValueError("--antes não pode ser vazio")
    if depois is None:
        raise ValueError("--antes exige --depois (use --depois '' para apagar o trecho)")
    ocorrencias = atual.count(antes)
    if ocorrencias == 0:
        raise ValueError("trecho não encontrado no corpo do item")
    if ocorrencias > 1 and not todos:
        raise ValueError(
            f"trecho aparece {ocorrencias} vezes no corpo; informe mais contexto ou use --todos"
        )
    return atual.replace(antes, depois) if todos else atual.replace(antes, depois, 1)


def editar_corpo(atual: str, edicao: EdicaoDeCorpo, *, teto: int = TETO_CORPO_CHARS) -> str:
    modos = sum(
        bool(cond)
        for cond in (
            edicao.limpar,
            edicao.substituir is not None,
            edicao.anexar is not None,
            edicao.antes is not None,
        )
    )
    if modos != 1:
        raise ValueError("informe exatamente uma operação: --anexar, --antes/--depois, --substituir ou --limpar")
    if edicao.limpar:
        novo = ""
    elif edicao.substituir is not None:
        novo = edicao.substituir
    elif edicao.anexar is not None:
        novo = _anexar_corpo(atual, edicao.anexar)
    else:
        novo = _trocar_trecho_corpo(atual, edicao.antes or "", edicao.depois, todos=edicao.todos)
    validar_teto_corpo(novo, teto=teto)
    return novo


def chave(sessao_id: str, entidade: str) -> str:
    return f"lousa:{{{sessao_id}}}:{entidade}"


def chave_trabalho(cadeira: str) -> str:
    return f"lousa:trabalho:{{{cadeira.strip()}}}"


def normalizar_card(card: int | str | None) -> str | None:
    if card is None:
        return None
    texto = str(card).strip().lstrip("#").strip()
    return texto or None


def chave_item_trabalho(card: int | str | None = None, turno: str | None = None) -> str:
    card_norm = normalizar_card(card)
    if card_norm:
        return f"card:{card_norm}"
    turno_norm = (turno or "").strip()
    if turno_norm:
        return f"turno:{turno_norm}"
    raise ValueError("chave do trabalho exige card ou id do turno")


def agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Ocasiao:
    card: str | None = None
    pedido: str | None = None
    chapeu: str | None = None
    estado_card: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "card", normalizar_card(self.card))
        object.__setattr__(self, "pedido", (self.pedido or "").strip() or None)
        object.__setattr__(self, "chapeu", (self.chapeu or "").strip() or None)
        object.__setattr__(self, "estado_card", (self.estado_card or "").strip() or None)

    def vazia(self) -> bool:
        return not (self.card or self.pedido or self.chapeu)

    def como_dict(self) -> dict[str, str | None]:
        return {
            "card": self.card,
            "pedido": self.pedido,
            "chapeu": self.chapeu,
            "estado_card": self.estado_card,
        }

    @classmethod
    def de_dict(cls, dado: object) -> Ocasiao | None:
        if not isinstance(dado, dict):
            return None
        oc = cls(
            card=dado.get("card"),
            pedido=dado.get("pedido"),
            chapeu=dado.get("chapeu"),
            estado_card=dado.get("estado_card"),
        )
        return None if oc.vazia() and oc.estado_card is None else oc


def _validar_campos_item(
    chave_norm: str, cadeira_norm: str, situacao_norm: str, ocasiao: Ocasiao | None
) -> None:
    if not chave_norm:
        raise ValueError("chave do trabalho não pode ser vazia")
    if not cadeira_norm:
        raise ValueError("cadeira do trabalho não pode ser vazia")
    if situacao_norm not in SITUACOES_TRABALHO:
        raise ValueError(f"situação inválida: {situacao_norm!r}")
    if situacao_norm == "guardado" and (ocasiao is None or ocasiao.vazia()):
        raise OcasiaoAusente("ocasião de voltar falta para guardar o trabalho")


@dataclass(frozen=True)
class ItemDeTrabalho:
    chave: str
    cadeira: str
    situacao: str = "em_curso"
    card: str | None = None
    turno: str | None = None
    estagio: str = ""
    proxima_jogada: str = ""
    corpo: str = ""
    chapeu: str | None = None
    ocasiao: Ocasiao | None = None
    guardado_em: str | None = None
    atualizado_em: str | None = None

    def __post_init__(self) -> None:
        chave_norm = (self.chave or "").strip()
        cadeira_norm = (self.cadeira or "").strip()
        situacao_norm = (self.situacao or "em_curso").strip()
        _validar_campos_item(chave_norm, cadeira_norm, situacao_norm, self.ocasiao)

        card_norm = normalizar_card(self.card) or (
            normalizar_card(chave_norm.split(":", 1)[1]) if chave_norm.startswith("card:") else None
        )
        turno_norm = (self.turno or "").strip() or (
            chave_norm.split(":", 1)[1].strip() if chave_norm.startswith("turno:") else None
        ) or None

        agora = agora_iso()
        atualizado = (self.atualizado_em or "").strip() or agora
        guardado = (self.guardado_em or "").strip() or (atualizado if situacao_norm == "guardado" else None)

        object.__setattr__(self, "chave", chave_norm)
        object.__setattr__(self, "cadeira", cadeira_norm)
        object.__setattr__(self, "situacao", situacao_norm)
        object.__setattr__(self, "card", card_norm)
        object.__setattr__(self, "turno", turno_norm)
        object.__setattr__(self, "estagio", (self.estagio or "").strip())
        object.__setattr__(self, "proxima_jogada", (self.proxima_jogada or "").strip())
        object.__setattr__(self, "corpo", "" if self.corpo is None else str(self.corpo))
        object.__setattr__(self, "chapeu", (self.chapeu or "").strip() or None)
        object.__setattr__(self, "guardado_em", guardado)
        object.__setattr__(self, "atualizado_em", atualizado)

    def como_dict(self) -> dict[str, object]:
        return {
            "chave": self.chave,
            "cadeira": self.cadeira,
            "situacao": self.situacao,
            "card": self.card,
            "turno": self.turno,
            "estagio": self.estagio,
            "proxima_jogada": self.proxima_jogada,
            "corpo": self.corpo,
            "chapeu": self.chapeu,
            "ocasiao": self.ocasiao.como_dict() if self.ocasiao is not None else None,
            "guardado_em": self.guardado_em,
            "atualizado_em": self.atualizado_em,
        }

    @classmethod
    def de_dict(cls, dado: dict[str, Any]) -> ItemDeTrabalho:
        return cls(
            chave=str(dado.get("chave") or ""),
            cadeira=str(dado.get("cadeira") or ""),
            situacao=str(dado.get("situacao") or "em_curso"),
            card=dado.get("card"),
            turno=dado.get("turno"),
            estagio=str(dado.get("estagio") or ""),
            proxima_jogada=str(dado.get("proxima_jogada") or ""),
            corpo=str(dado.get("corpo") or ""),
            chapeu=dado.get("chapeu"),
            ocasiao=Ocasiao.de_dict(dado.get("ocasiao")),
            guardado_em=dado.get("guardado_em"),
            atualizado_em=dado.get("atualizado_em"),
        )


@runtime_checkable
class LousaDeTrabalho(Protocol):
    def gravar_trabalho(self, cadeira: str, item: ItemDeTrabalho) -> None: ...
    def ler_trabalho(self, cadeira: str, chave_item: str) -> ItemDeTrabalho | None: ...
    def listar_trabalhos(self, cadeira: str, situacao: str | None = None) -> list[ItemDeTrabalho]: ...
    def apagar_trabalho(self, cadeira: str, chave_item: str) -> bool: ...


def _ordenar_itens(itens: list[ItemDeTrabalho]) -> list[ItemDeTrabalho]:
    return sorted(itens, key=lambda i: (i.atualizado_em or "", i.chave))


def _caminho_msg_mem_no_armario(armario: Path, host: str, porta: int) -> str:
    try:
        texto = armario.read_text(encoding="utf-8")
    except OSError as exc:
        raise Fora(f"memória de trabalho em {host}:{porta}: armário ausente em {armario}: {exc}") from None
    em_alvo = False
    for bruta in texto.splitlines():
        linha = bruta.strip()
        if linha.startswith("- nome:"):
            em_alvo = linha.split(":", 1)[1].strip().strip("\"'") == "motor/MSG_MEM_SENHA"
        elif em_alvo and linha.startswith("caminho:"):
            caminho = linha.split(":", 1)[1].strip().strip("\"'")
            if caminho:
                return caminho
    raise Fora(f"memória de trabalho em {host}:{porta}: motor/MSG_MEM_SENHA não declarado em {armario}")


def _ler_senha_msg_mem_stdlib(instancia_dir: Path | None, host: str, porta: int) -> str:
    inst = instancia_dir or Path(os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa"))
    release = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
    rel = _caminho_msg_mem_no_armario(release / "core" / "deploy" / "armario-de-chaves.yaml", host, porta)
    arq = Path(rel) if Path(rel).is_absolute() else inst / rel
    try:
        valor = arq.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise Fora(f"memória de trabalho em {host}:{porta}: segredo ausente em {arq}: {exc}") from None
    if not valor:
        raise Fora(f"memória de trabalho em {host}:{porta}: segredo vazio em {arq}")
    return valor


def _ler_resp2(f: BinaryIO) -> Any:
    linha = f.readline()
    if not linha.endswith(b"\r\n"):
        raise ValueError("resposta cortada")
    tipo, resto = linha[:1], linha[1:-2]
    if tipo == b"+":
        return resto.decode()
    if tipo == b"-":
        raise _ErroRESP2(resto.decode("utf-8", errors="replace"))
    if tipo == b":":
        return int(resto)
    if tipo == b"$":
        n = int(resto)
        if n < 0:
            return None
        return f.read(n + 2)[:-2].decode("utf-8", errors="replace")
    if tipo == b"*":
        n = int(resto)
        return None if n < 0 else [_ler_resp2(f) for _ in range(n)]
    raise ValueError(f"resposta desconhecida: {linha[:20]!r}")


def _parsear_itens_json(valores: Iterable[Any], situacao: str | None) -> list[ItemDeTrabalho]:
    itens: list[ItemDeTrabalho] = []
    for valor in valores:
        dado = valor
        if isinstance(valor, str):
            try:
                dado = json.loads(valor)
            except ValueError:
                continue
        if not isinstance(dado, dict):
            continue
        try:
            item = ItemDeTrabalho.de_dict(dado)
        except ValueError:
            continue
        if situacao is None or item.situacao == situacao:
            itens.append(item)
    return _ordenar_itens(itens)


class Lousa:
    def __init__(
        self,
        host: str | None = None,
        porta: int | None = None,
        espera_s: float = 2.0,
        *,
        senha: str | None = None,
        instancia_dir: Path | None = None,
    ) -> None:
        self.host = host or os.environ.get("MEM_REDIS_HOST", "127.0.0.1")
        self.porta = int(porta or os.environ.get("MEM_REDIS_PORT", "6380"))
        self.espera_s = espera_s
        self._senha = senha
        self._instancia_dir = instancia_dir

    def _obter_senha(self) -> str:
        if self._senha is not None:
            return self._senha
        return _ler_senha_msg_mem_stdlib(self._instancia_dir, self.host, self.porta)

    def _consultar_tipo_chave(self, chave_alvo: str) -> str:
        if not chave_alvo:
            return "desconhecido"
        senha = self._obter_senha()
        envio: list[tuple[object, ...]] = ([
            ("AUTH", "default", senha),
            ("TYPE", chave_alvo),
        ] if senha else [("TYPE", chave_alvo)])
        carga = b"".join(self._codificar_comando(cmd) for cmd in envio)
        try:
            with socket.create_connection((self.host, self.porta), timeout=self.espera_s) as s, s.makefile("rb") as f:
                s.sendall(carga)
                respostas = [_ler_resp2(f) for _ in envio]
            tipo = respostas[-1]
            return str(tipo).strip() or "desconhecido"
        except (OSError, ValueError, _ErroRESP2):
            return "desconhecido"

    def _construir_tipo_incompativel(self, cmd_nome: str, chave_alvo: str) -> TipoIncompativel:
        nome_cmd = cmd_nome.upper()
        return TipoIncompativel(
            chave_alvo,
            tipo_encontrado=self._consultar_tipo_chave(chave_alvo),
            tipo_esperado=_TIPO_ESPERADO_POR_COMANDO.get(nome_cmd, "desconhecido"),
            origem=f"{nome_cmd} em {self.host}:{self.porta}",
        )

    def _manda(self, comandos: list[tuple[object, ...]]) -> list[Any]:
        senha = self._obter_senha()
        envio = [("AUTH", "default", senha), *comandos] if senha else list(comandos)
        carga = b"".join(self._codificar_comando(comando) for comando in envio)
        wrongtype: tuple[str, str] | None = None
        try:
            with socket.create_connection((self.host, self.porta), timeout=self.espera_s) as s, s.makefile("rb") as f:
                s.sendall(carga)
                respostas: list[Any] = []
                for cmd in envio:
                    try:
                        respostas.append(_ler_resp2(f))
                    except _ErroRESP2 as erro:
                        texto = str(erro)
                        if texto.startswith("WRONGTYPE"):
                            if wrongtype is None:
                                cmd_nome = str(cmd[0]).upper() if cmd else ""
                                chave_alvo = str(cmd[1]) if len(cmd) > 1 else ""
                                wrongtype = (cmd_nome, chave_alvo)
                            respostas.append(None)
                            continue
                        raise ValueError(texto) from None
        except (OSError, ValueError) as erro:
            msg = str(erro).replace(senha, "[redigido]") if senha else str(erro)
            raise Fora(f"memória de trabalho em {self.host}:{self.porta}: {msg}") from None
        if wrongtype is not None:
            raise self._construir_tipo_incompativel(wrongtype[0], wrongtype[1])
        return respostas[1:] if senha else respostas

    def ler_campo_sessao(self, sessao_id: str, campo: str) -> str:
        bruto = self._manda([("HGET", f"sessao:{sessao_id}", campo)])[0]
        return str(bruto or "").strip()

    def gravar_campo_sessao(self, sessao_id: str, campo: str, valor: str) -> None:
        if sessao_id and campo:
            self._manda([("HSET", f"sessao:{sessao_id}", campo, str(valor))])

    def gravar_trabalho(self, cadeira: str, item: ItemDeTrabalho) -> None:
        if item.situacao == "guardado" and (item.ocasiao is None or item.ocasiao.vazia()):
            raise OcasiaoAusente("ocasião de voltar falta para guardar o trabalho")
        validar_teto_corpo(item.corpo)
        carga = json.dumps(item.como_dict(), ensure_ascii=False)
        self._manda([("HSET", chave_trabalho(cadeira), item.chave, carga)])

    def ler_trabalho(self, cadeira: str, chave_item: str) -> ItemDeTrabalho | None:
        bruto = self._manda([("HGET", chave_trabalho(cadeira), chave_item)])[0]
        if not bruto:
            return None
        try:
            dado = json.loads(bruto)
        except ValueError as erro:
            raise Fora(f"item {chave_item} ilegível na lousa: {erro}") from None
        return ItemDeTrabalho.de_dict(dado) if isinstance(dado, dict) else None

    def listar_trabalhos(self, cadeira: str, situacao: str | None = None) -> list[ItemDeTrabalho]:
        plano = self._manda([("HGETALL", chave_trabalho(cadeira))])[0] or []
        bruto = dict(zip(plano[0::2], plano[1::2], strict=False))
        return _parsear_itens_json(bruto.values(), situacao)

    def apagar_trabalho(self, cadeira: str, chave_item: str) -> bool:
        removidos = self._manda([("HDEL", chave_trabalho(cadeira), chave_item)])[0]
        return bool(removidos)

    @staticmethod
    def _codificar_comando(comando: tuple[object, ...]) -> bytes:
        partes = [str(p).encode("utf-8") for p in comando]
        return b"*%d\r\n" % len(partes) + b"".join(b"$%d\r\n%s\r\n" % (len(p), p) for p in partes)

    def _enviar_no_socket(self, sock: socket.socket, leitor: BinaryIO, comando: tuple[object, ...]) -> Any:
        sock.sendall(self._codificar_comando(comando))
        return _ler_resp2(leitor)

    def _executar_transacao_rascunho(
        self,
        chave_hash: str,
        nome: str,
        transformar: Callable[[RascunhoDeTrabalho | None], tuple[Any, list[tuple[object, ...]]]],
    ) -> Any:
        senha = self._obter_senha()
        try:
            with socket.create_connection((self.host, self.porta), timeout=self.espera_s) as sock:
                with sock.makefile("rb") as leitor:
                    if senha:
                        self._enviar_no_socket(sock, leitor, ("AUTH", "default", senha))
                    self._enviar_no_socket(sock, leitor, ("WATCH", chave_hash))
                    bruto = self._enviar_no_socket(sock, leitor, ("HGET", chave_hash, nome))
                    atual = self._decodificar_rascunho(bruto)
                    try:
                        resultado, comandos = transformar(atual)
                    except Exception:
                        self._enviar_no_socket(sock, leitor, ("UNWATCH",))
                        raise
                    if not comandos:
                        self._enviar_no_socket(sock, leitor, ("UNWATCH",))
                        return resultado
                    self._enviar_no_socket(sock, leitor, ("MULTI",))
                    for cmd in comandos:
                        self._enviar_no_socket(sock, leitor, cmd)
                    exec_resp = self._enviar_no_socket(sock, leitor, ("EXEC",))
                    if exec_resp is None:
                        bruto_pos = self._enviar_no_socket(sock, leitor, ("HGET", chave_hash, nome))
                        atual_pos = self._decodificar_rascunho(bruto_pos)
                        raise ConflitoDeVersao(
                            chave_hash.removeprefix("lousa:rascunho:"),
                            nome,
                            versao_atual=atual_pos.versao if atual_pos else None,
                            versao_informada=atual.versao if atual else None,
                        )
                    return resultado
        except (CaminhoRecusado, ConflitoDeVersao, RascunhoInexistente, PedidoDivergente, RascunhoExcedido):
            raise
        except _ErroRESP2 as erro:
            texto = str(erro)
            if texto.startswith("WRONGTYPE"):
                raise self._construir_tipo_incompativel("HGET", chave_hash) from None
            msg = texto.replace(senha, "[redigido]") if senha else texto
            raise Fora(f"memória de trabalho em {self.host}:{self.porta}: {msg}") from None
        except (OSError, ValueError) as erro:
            msg = str(erro).replace(senha, "[redigido]") if senha else str(erro)
            raise Fora(f"memória de trabalho em {self.host}:{self.porta}: {msg}") from None

    @staticmethod
    def _decodificar_rascunho(bruto: Any) -> RascunhoDeTrabalho | None:
        if not bruto:
            return None
        try:
            dado = json.loads(bruto) if isinstance(bruto, str) else bruto
        except ValueError as erro:
            raise Fora(f"rascunho ilegível na lousa: {erro}") from None
        return RascunhoDeTrabalho.de_dict(dado) if isinstance(dado, Mapping) else None

    def gravar_rascunho(
        self,
        trabalho: str,
        nome: str,
        conteudo: str,
        *,
        autor_cadeira: str,
        autor_sessao: str,
        versao: str | None = None,
        pedido: str | None = None,
    ) -> ResultadoGravacaoRascunho:
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        chave_hash = chave_rascunhos_trabalho(trab_norm)

        def _passo(atual: RascunhoDeTrabalho | None) -> tuple[ResultadoGravacaoRascunho, list[tuple[object, ...]]]:
            res = _aplicar_escrita_rascunho(
                atual,
                trabalho=trab_norm,
                nome=nome_norm,
                conteudo=conteudo,
                autor_cadeira=autor_cadeira,
                autor_sessao=autor_sessao,
                versao=versao,
                pedido=pedido,
            )
            if res.ja_gravado:
                return res, []
            carga = json.dumps(res.rascunho.como_dict(incluir_conteudo=True, incluir_pedidos=True), ensure_ascii=False)
            return res, [
                ("HSET", chave_hash, nome_norm, carga),
                ("SADD", CHAVE_RASCUNHOS_TRABALHOS, trab_norm),
            ]

        return self._executar_transacao_rascunho(chave_hash, nome_norm, _passo)

    def ler_rascunho(self, trabalho: str, nome: str) -> RascunhoDeTrabalho | None:
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        bruto = self._manda([("HGET", chave_rascunhos_trabalho(trab_norm), nome_norm)])[0]
        return self._decodificar_rascunho(bruto)

    def listar_rascunhos(self, trabalho: str | None = None) -> list[RascunhoDeTrabalho]:
        if trabalho is not None:
            trabalhos = [normalizar_trabalho_rascunho(trabalho)]
        else:
            membros = self._manda([("SMEMBERS", CHAVE_RASCUNHOS_TRABALHOS)])[0] or []
            trabalhos = sorted(str(m) for m in membros if m)
        if not trabalhos:
            return []
        respostas = self._manda([("HGETALL", chave_rascunhos_trabalho(t)) for t in trabalhos])
        itens: list[RascunhoDeTrabalho] = []
        for plano in respostas:
            if not plano:
                continue
            bruto = dict(zip(plano[0::2], plano[1::2], strict=False))
            for val in bruto.values():
                rasc = self._decodificar_rascunho(val)
                if rasc is not None:
                    itens.append(rasc)
        return _ordenar_rascunhos(itens)

    def apagar_rascunho(self, trabalho: str, nome: str, *, versao: str) -> bool:
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        chave_hash = chave_rascunhos_trabalho(trab_norm)
        versao_limpa = (versao or "").strip()

        def _passo(atual: RascunhoDeTrabalho | None) -> tuple[bool, list[tuple[object, ...]]]:
            if atual is None:
                raise RascunhoInexistente(trab_norm, nome_norm)
            if not versao_limpa or versao_limpa != atual.versao:
                raise ConflitoDeVersao(
                    trab_norm, nome_norm, versao_atual=atual.versao, versao_informada=versao_limpa or None
                )
            return True, [("HDEL", chave_hash, nome_norm)]

        removido = bool(self._executar_transacao_rascunho(chave_hash, nome_norm, _passo))
        if removido:
            restantes = self._manda([("HLEN", chave_hash)])[0]
            if not restantes:
                self._manda([("SREM", CHAVE_RASCUNHOS_TRABALHOS, trab_norm)])
        return removido

    def apagar_rascunhos_trabalho(self, trabalho: str) -> int:
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        chave_hash = chave_rascunhos_trabalho(trab_norm)
        qtd = int(self._manda([("HLEN", chave_hash)])[0] or 0)
        self._manda([("DEL", chave_hash), ("SREM", CHAVE_RASCUNHOS_TRABALHOS, trab_norm)])
        return qtd


class LousaEmMemoria:
    def __init__(self, *, fora: bool = False) -> None:
        self.fora = fora
        self._trabalhos: dict[str, dict[str, dict[str, object]]] = {}
        self._rascunhos: dict[str, dict[str, dict[str, Any]]] = {}

    def _checa(self) -> None:
        if self.fora:
            raise Fora("memória de trabalho fora (memória)")

    def gravar_trabalho(self, cadeira: str, item: ItemDeTrabalho) -> None:
        self._checa()
        if item.situacao == "guardado" and (item.ocasiao is None or item.ocasiao.vazia()):
            raise OcasiaoAusente("ocasião de voltar falta para guardar o trabalho")
        validar_teto_corpo(item.corpo)
        self._trabalhos.setdefault(cadeira.strip(), {})[item.chave] = item.como_dict()

    def ler_trabalho(self, cadeira: str, chave_item: str) -> ItemDeTrabalho | None:
        self._checa()
        dado = self._trabalhos.get(cadeira.strip(), {}).get(chave_item)
        return ItemDeTrabalho.de_dict(dado) if isinstance(dado, dict) else None

    def listar_trabalhos(self, cadeira: str, situacao: str | None = None) -> list[ItemDeTrabalho]:
        self._checa()
        return _parsear_itens_json(self._trabalhos.get(cadeira.strip(), {}).values(), situacao)

    def apagar_trabalho(self, cadeira: str, chave_item: str) -> bool:
        self._checa()
        mapa = self._trabalhos.get(cadeira.strip())
        if not mapa or chave_item not in mapa:
            return False
        del mapa[chave_item]
        return True

    def gravar_rascunho(
        self,
        trabalho: str,
        nome: str,
        conteudo: str,
        *,
        autor_cadeira: str,
        autor_sessao: str,
        versao: str | None = None,
        pedido: str | None = None,
    ) -> ResultadoGravacaoRascunho:
        self._checa()
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        atual_dict = self._rascunhos.get(trab_norm, {}).get(nome_norm)
        atual = RascunhoDeTrabalho.de_dict(atual_dict) if isinstance(atual_dict, Mapping) else None
        res = _aplicar_escrita_rascunho(
            atual,
            trabalho=trab_norm,
            nome=nome_norm,
            conteudo=conteudo,
            autor_cadeira=autor_cadeira,
            autor_sessao=autor_sessao,
            versao=versao,
            pedido=pedido,
        )
        if not res.ja_gravado:
            self._rascunhos.setdefault(trab_norm, {})[nome_norm] = res.rascunho.como_dict(
                incluir_conteudo=True, incluir_pedidos=True
            )
        return res

    def ler_rascunho(self, trabalho: str, nome: str) -> RascunhoDeTrabalho | None:
        self._checa()
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        dado = self._rascunhos.get(trab_norm, {}).get(nome_norm)
        return RascunhoDeTrabalho.de_dict(dado) if isinstance(dado, Mapping) else None

    def listar_rascunhos(self, trabalho: str | None = None) -> list[RascunhoDeTrabalho]:
        self._checa()
        if trabalho is not None:
            trab_norm = normalizar_trabalho_rascunho(trabalho)
            mapa = self._rascunhos.get(trab_norm, {})
            return _ordenar_rascunhos(
                RascunhoDeTrabalho.de_dict(d) for d in mapa.values() if isinstance(d, Mapping)
            )
        itens = [
            RascunhoDeTrabalho.de_dict(d)
            for mapa in self._rascunhos.values()
            for d in mapa.values()
            if isinstance(d, Mapping)
        ]
        return _ordenar_rascunhos(itens)

    def apagar_rascunho(self, trabalho: str, nome: str, *, versao: str) -> bool:
        self._checa()
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        mapa = self._rascunhos.get(trab_norm)
        atual_dict = mapa.get(nome_norm) if isinstance(mapa, dict) else None
        if not isinstance(atual_dict, Mapping):
            raise RascunhoInexistente(trab_norm, nome_norm)
        atual = RascunhoDeTrabalho.de_dict(atual_dict)
        versao_limpa = (versao or "").strip()
        if not versao_limpa or versao_limpa != atual.versao:
            raise ConflitoDeVersao(
                trab_norm, nome_norm, versao_atual=atual.versao, versao_informada=versao_limpa or None
            )
        del mapa[nome_norm]
        if not mapa:
            del self._rascunhos[trab_norm]
        return True

    def apagar_rascunhos_trabalho(self, trabalho: str) -> int:
        self._checa()
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        mapa = self._rascunhos.pop(trab_norm, None)
        return len(mapa) if isinstance(mapa, dict) else 0


class LousaFixtura:
    def __init__(self, caminho: str | Path) -> None:
        self.caminho = Path(caminho)

    def _ler(self) -> dict[str, Any]:
        try:
            dado = json.loads(self.caminho.read_text(encoding="utf-8"))
        except (OSError, ValueError) as erro:
            raise Fora(f"fixtura da memória ilegível: {erro}") from None
        if not isinstance(dado, dict):
            raise Fora("fixtura da memória fora de forma")
        if dado.get("fora"):
            raise Fora("memória de trabalho fora (fixtura)")
        return dado

    def _gravar(self, dado: dict[str, Any]) -> None:
        pasta = self.caminho.parent
        pasta.mkdir(parents=True, exist_ok=True)
        fd, tmp_nome = tempfile.mkstemp(prefix=".lousa-", suffix=".json", dir=str(pasta))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as arq:
                json.dump(dado, arq, ensure_ascii=False)
                arq.flush()
                os.fsync(arq.fileno())
            os.replace(tmp_nome, self.caminho)
        except OSError as erro:
            try:
                os.unlink(tmp_nome)
            except OSError:
                pass
            raise Fora(f"falha ao gravar fixtura da memória: {erro}") from None

    def gravar_trabalho(self, cadeira: str, item: ItemDeTrabalho) -> None:
        if item.situacao == "guardado" and (item.ocasiao is None or item.ocasiao.vazia()):
            raise OcasiaoAusente("ocasião de voltar falta para guardar o trabalho")
        validar_teto_corpo(item.corpo)
        dado = self._ler()
        trabalhos = dado.get("trabalhos")
        if not isinstance(trabalhos, dict):
            trabalhos = {}
        por_cadeira = trabalhos.get(cadeira.strip())
        if not isinstance(por_cadeira, dict):
            por_cadeira = {}
        por_cadeira[item.chave] = item.como_dict()
        trabalhos[cadeira.strip()] = por_cadeira
        dado["trabalhos"] = trabalhos
        self._gravar(dado)

    def ler_trabalho(self, cadeira: str, chave_item: str) -> ItemDeTrabalho | None:
        dado = self._ler()
        trabalhos = dado.get("trabalhos")
        por_cadeira = trabalhos.get(cadeira.strip()) if isinstance(trabalhos, dict) else None
        item_dict = por_cadeira.get(chave_item) if isinstance(por_cadeira, dict) else None
        return ItemDeTrabalho.de_dict(item_dict) if isinstance(item_dict, dict) else None

    def listar_trabalhos(self, cadeira: str, situacao: str | None = None) -> list[ItemDeTrabalho]:
        dado = self._ler()
        trabalhos = dado.get("trabalhos")
        por_cadeira = trabalhos.get(cadeira.strip()) if isinstance(trabalhos, dict) else None
        if not isinstance(por_cadeira, dict):
            return []
        return _parsear_itens_json(por_cadeira.values(), situacao)

    def apagar_trabalho(self, cadeira: str, chave_item: str) -> bool:
        dado = self._ler()
        trabalhos = dado.get("trabalhos")
        por_cadeira = trabalhos.get(cadeira.strip()) if isinstance(trabalhos, dict) else None
        if not isinstance(por_cadeira, dict) or chave_item not in por_cadeira:
            return False
        del por_cadeira[chave_item]
        trabalhos[cadeira.strip()] = por_cadeira
        dado["trabalhos"] = trabalhos
        self._gravar(dado)
        return True

    def ler_campo_sessao(self, sessao_id: str, campo: str) -> str:
        dado = self._ler()
        por_sessao = dado.get("sessoes")
        mapa = por_sessao[sessao_id] if isinstance(por_sessao, dict) and sessao_id in por_sessao else None
        return str(mapa.get(campo) or "").strip() if isinstance(mapa, dict) else ""

    def gravar_campo_sessao(self, sessao_id: str, campo: str, valor: str) -> None:
        if not sessao_id or not campo:
            return
        lock_path = self.caminho.with_suffix(self.caminho.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            try:
                dado = self._ler() if self.caminho.exists() else {}
                tabela = dado.get("sessoes")
                if not isinstance(tabela, dict):
                    tabela = {}
                mapa = tabela.get(sessao_id)
                if not isinstance(mapa, dict):
                    mapa = {}
                mapa[campo] = str(valor)
                tabela[sessao_id] = mapa
                dado["sessoes"] = tabela
                self._gravar(dado)
            finally:
                fcntl.flock(lk.fileno(), fcntl.LOCK_UN)

    def _com_lock(self, acao: Callable[[dict[str, Any]], Any]) -> Any:
        lock_path = self.caminho.with_suffix(self.caminho.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="utf-8") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            try:
                dado = self._ler()
                return acao(dado)
            finally:
                fcntl.flock(lk.fileno(), fcntl.LOCK_UN)

    def gravar_rascunho(
        self,
        trabalho: str,
        nome: str,
        conteudo: str,
        *,
        autor_cadeira: str,
        autor_sessao: str,
        versao: str | None = None,
        pedido: str | None = None,
    ) -> ResultadoGravacaoRascunho:
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)

        def _acao(dado: dict[str, Any]) -> ResultadoGravacaoRascunho:
            rascunhos = dado.get("rascunhos")
            if not isinstance(rascunhos, dict):
                rascunhos = {}
            por_trab = rascunhos.get(trab_norm)
            if not isinstance(por_trab, dict):
                por_trab = {}
            atual_dict = por_trab.get(nome_norm)
            atual = RascunhoDeTrabalho.de_dict(atual_dict) if isinstance(atual_dict, Mapping) else None
            res = _aplicar_escrita_rascunho(
                atual,
                trabalho=trab_norm,
                nome=nome_norm,
                conteudo=conteudo,
                autor_cadeira=autor_cadeira,
                autor_sessao=autor_sessao,
                versao=versao,
                pedido=pedido,
            )
            if not res.ja_gravado:
                por_trab[nome_norm] = res.rascunho.como_dict(incluir_conteudo=True, incluir_pedidos=True)
                rascunhos[trab_norm] = por_trab
                dado["rascunhos"] = rascunhos
                self._gravar(dado)
            return res

        return self._com_lock(_acao)

    def ler_rascunho(self, trabalho: str, nome: str) -> RascunhoDeTrabalho | None:
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        dado = self._ler()
        rascunhos = dado.get("rascunhos")
        por_trab = rascunhos.get(trab_norm) if isinstance(rascunhos, dict) else None
        item = por_trab.get(nome_norm) if isinstance(por_trab, dict) else None
        return RascunhoDeTrabalho.de_dict(item) if isinstance(item, Mapping) else None

    def listar_rascunhos(self, trabalho: str | None = None) -> list[RascunhoDeTrabalho]:
        dado = self._ler()
        rascunhos = dado.get("rascunhos")
        if not isinstance(rascunhos, dict):
            return []
        if trabalho is not None:
            trab_norm = normalizar_trabalho_rascunho(trabalho)
            por_trab = rascunhos.get(trab_norm)
            if not isinstance(por_trab, dict):
                return []
            return _ordenar_rascunhos(
                RascunhoDeTrabalho.de_dict(v) for v in por_trab.values() if isinstance(v, Mapping)
            )
        itens = [
            RascunhoDeTrabalho.de_dict(v)
            for por_trab in rascunhos.values()
            if isinstance(por_trab, dict)
            for v in por_trab.values()
            if isinstance(v, Mapping)
        ]
        return _ordenar_rascunhos(itens)

    def apagar_rascunho(self, trabalho: str, nome: str, *, versao: str) -> bool:
        trab_norm = normalizar_trabalho_rascunho(trabalho)
        nome_norm = validar_nome_rascunho(nome)
        versao_limpa = (versao or "").strip()

        def _acao(dado: dict[str, Any]) -> bool:
            rascunhos = dado.get("rascunhos")
            por_trab = rascunhos.get(trab_norm) if isinstance(rascunhos, dict) else None
            atual_dict = por_trab.get(nome_norm) if isinstance(por_trab, dict) else None
            if not isinstance(atual_dict, Mapping):
                raise RascunhoInexistente(trab_norm, nome_norm)
            atual = RascunhoDeTrabalho.de_dict(atual_dict)
            if not versao_limpa or versao_limpa != atual.versao:
                raise ConflitoDeVersao(
                    trab_norm, nome_norm, versao_atual=atual.versao, versao_informada=versao_limpa or None
                )
            del por_trab[nome_norm]
            if not por_trab:
                del rascunhos[trab_norm]
            dado["rascunhos"] = rascunhos
            self._gravar(dado)
            return True

        return bool(self._com_lock(_acao))

    def apagar_rascunhos_trabalho(self, trabalho: str) -> int:
        trab_norm = normalizar_trabalho_rascunho(trabalho)

        def _acao(dado: dict[str, Any]) -> int:
            rascunhos = dado.get("rascunhos")
            if not isinstance(rascunhos, dict) or trab_norm not in rascunhos:
                return 0
            por_trab = rascunhos.pop(trab_norm)
            dado["rascunhos"] = rascunhos
            self._gravar(dado)
            return len(por_trab) if isinstance(por_trab, dict) else 0

        return int(self._com_lock(_acao))


def lousa_do_ambiente() -> Lousa | LousaFixtura:
    fixtura = (os.environ.get("PF_VALKEY_FIXTURE") or "").strip()
    return LousaFixtura(fixtura) if fixtura else Lousa()


def _sem_acento(texto: str) -> str:
    nfd = unicodedata.normalize("NFD", texto or "")
    return "".join(c for c in nfd if unicodedata.category(c) != "Mn").casefold().strip()


def _normalizar_estado(estado: str | None) -> str:
    return _sem_acento((estado or "").split("(", 1)[0].strip())


def _instante(valor: datetime | str | float | None) -> float | None:
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    if isinstance(valor, datetime):
        return (valor.replace(tzinfo=timezone.utc) if valor.tzinfo is None else valor).timestamp()
    s = valor.strip()
    if not _RE_ISO_VALIDO.match(s):
        return None
    dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).timestamp()


def estado_eh_terminal(info: object) -> bool:
    if info is None or isinstance(info, bool):
        return False
    if isinstance(info, Mapping):
        if _sem_acento(str(info.get("estado_fase") or info.get("fase") or "")) == "terminal":
            return True
        return _normalizar_estado(str(info.get("estado") or info.get("estado_derivado") or "")) in ESTADOS_TERMINAIS
    if isinstance(info, str) and not _RE_ISO_VALIDO.match(info.strip()):
        return _normalizar_estado(info) in ESTADOS_TERMINAIS
    return False


def _extrair_info_json(texto: str) -> dict[str, str] | None:
    dado: object = None
    try:
        dado = json.loads(texto)
    except ValueError:
        dado = None
    if not isinstance(dado, dict):
        return None
    info: dict[str, str] = {}
    est = dado.get("estado") or dado.get("estado_derivado")
    if est:
        info["estado"] = str(est).strip()
    for campo in ("cadeira", "executor"):
        val = dado.get(campo)
        if val and str(val).strip() and str(val).strip().lower() != "null":
            info[campo] = str(val).strip()
    return info or None


def _extrair_info_linha(linha: str) -> dict[str, str] | None:
    partes = [p.strip() for p in linha.split("·")]
    info: dict[str, str] = {}
    if len(partes) >= _CAMPOS_MIN_CABECALHO and partes[2]:
        est = partes[2].split("(", 1)[0].strip()
        if est:
            info["estado"] = est
    for parte in partes[3:]:
        if ":" not in parte:
            continue
        k, v = parte.split(":", 1)
        k_norm, v_limpo = _sem_acento(k), v.strip()
        if k_norm in ("cadeira", "executor") and v_limpo and v_limpo.lower() != "null":
            info[k_norm] = v_limpo
    return info or None


def extrair_info_de_cabecalho(saida: str) -> dict[str, str] | None:
    texto = (saida or "").strip()
    if not texto:
        return None
    if texto.startswith("{"):
        return _extrair_info_json(texto)
    for linha in texto.splitlines():
        s = linha.strip()
        if s.startswith("#") and "·" in s:
            info = _extrair_info_linha(s)
            if info:
                return info
    return None


def _achar_tarefas(pf_bin: Path | None = None) -> Path | None:
    candidatos: list[Path] = []
    if pf_bin is not None:
        candidatos.append(pf_bin)
    env_bin = (os.environ.get("PF_BIN") or "").strip()
    if env_bin:
        candidatos.append(Path(env_bin))
    candidatos.append(Path(__file__).resolve().parents[2] / "bin")
    for pasta in candidatos:
        for nome in ("tarefas", "tarefas.py"):
            cam = pasta / nome
            if cam.is_file():
                return cam
    no_path = shutil.which("tarefas")
    return Path(no_path) if no_path else None


def _normalizar_transicoes(bruto: Mapping[str, object] | None) -> dict[str, object]:
    if not bruto:
        return {}
    return {str(k).strip().lstrip("#"): v for k, v in bruto.items() if str(k).strip().lstrip("#")}


def _consultar_tarefas_cards(
    cards_unicos: list[str],
    exe: Path,
    avisos: list[str] | None,
    timeout_s: float,
) -> dict[str, object]:
    resultado: dict[str, object] = {}
    prefixo = [sys.executable, str(exe)] if exe.suffix == ".py" else [str(exe)]
    for card in cards_unicos:
        try:
            proc = subprocess.run(
                [*prefixo, "ler", card, "--cabecalho"],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as erro:
            if avisos is not None:
                avisos.append(f"rastreador indisponível ao consultar card #{card}: {erro}")
            continue
        if proc.returncode != 0:
            motivo = (proc.stderr or proc.stdout).strip()[:160] or f"exit {proc.returncode}"
            if avisos is not None:
                avisos.append(f"rastreador não respondeu para card #{card}: {motivo}")
            continue
        info = extrair_info_de_cabecalho(proc.stdout)
        if info:
            resultado[card] = info
    return resultado


def ler_estados_de_cards(
    cards: Iterable[str],
    avisos: list[str] | None = None,
    *,
    pf_bin: Path | None = None,
    timeout_s: float = 3.0,
) -> dict[str, object]:
    cards_unicos = sorted({str(c).strip().lstrip("#") for c in cards if c and str(c).strip()})
    fix = (os.environ.get("PF_CARDS_FIXTURE") or "").strip()
    if fix:
        try:
            bruto = json.loads(Path(fix).read_text(encoding="utf-8"))
        except (OSError, ValueError) as erro:
            if avisos is not None:
                avisos.append(f"rastreador (PF_CARDS_FIXTURE) ilegível: {erro}")
            return {}
        return _normalizar_transicoes(bruto) if isinstance(bruto, Mapping) else {}
    if not cards_unicos:
        return {}
    exe = _achar_tarefas(pf_bin)
    return _consultar_tarefas_cards(cards_unicos, exe, avisos, timeout_s) if exe else {}


def _item_vencido(item: ItemDeTrabalho, *, agora_ts: float, prazo_s: int) -> bool:
    ts = _instante(item.atualizado_em or item.guardado_em)
    return ts is not None and (agora_ts - ts) > prazo_s


def sanear_itens_da_lousa(
    cadeira: str,
    lousa: LousaDeTrabalho,
    *,
    situacao: str | None = None,
    avisos: list[str] | None = None,
    agora_ts: float | None = None,
) -> tuple[list[ItemDeTrabalho], dict[str, object]]:
    itens = lousa.listar_trabalhos(cadeira, situacao=situacao)
    cards_para_checar = [
        c
        for item in itens
        for c in (item.card, item.ocasiao.card if item.ocasiao else None)
        if c
    ]
    estados = _normalizar_transicoes(ler_estados_de_cards(cards_para_checar, avisos))
    agora = datetime.now(timezone.utc).timestamp() if agora_ts is None else agora_ts

    vivos: list[ItemDeTrabalho] = []
    for item in itens:
        evictar = bool(item.card and estado_eh_terminal(estados.get(item.card))) or _item_vencido(
            item, agora_ts=agora, prazo_s=PRAZO_ITEM_LOUSA_S
        )
        if not evictar:
            vivos.append(item)
            continue
        try:
            lousa.apagar_trabalho(cadeira, item.chave)
        except Fora as erro:
            if avisos is not None:
                avisos.append(f"lousa indisponível ao evictar {item.chave}: {erro}")
    return vivos, estados


def sanear_rascunhos_abertos(
    lousa: LousaDeRascunho,
    *,
    trabalho: str | None = None,
    avisos: list[str] | None = None,
) -> list[RascunhoDeTrabalho]:
    """Remove rascunhos de cards em estado terminal e devolve os rascunhos de trabalhos abertos."""
    itens = lousa.listar_rascunhos(trabalho=trabalho)
    cards = sorted(
        {
            item.trabalho.split(":", 1)[1]
            for item in itens
            if item.trabalho.startswith("card:")
        }
    )
    estados = _normalizar_transicoes(ler_estados_de_cards(cards, avisos)) if cards else {}
    trabalhos_fechados = {f"card:{card}" for card in cards if estado_eh_terminal(estados.get(card))}
    for trab in sorted(trabalhos_fechados):
        try:
            lousa.apagar_rascunhos_trabalho(trab)
        except Fora as erro:
            if avisos is not None:
                avisos.append(f"lousa indisponível ao limpar rascunhos de {trab}: {erro}")
    return [item for item in itens if item.trabalho not in trabalhos_fechados]


def _cli_sessao(argv: list[str]) -> int:
    if len(argv) >= _ARGS_GRAVAR_SESSAO and argv[0] == "gravar-sessao":
        sessao_id = (os.environ.get("PF_SESSAO") or "").strip()
        if not sessao_id or sessao_id == "-":
            return 0
        try:
            lousa_do_ambiente().gravar_campo_sessao(sessao_id, argv[1], argv[2])
        except Fora as erro:
            sys.stderr.write(f"lousa: {erro}\n")
            return 3
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli_sessao(sys.argv[1:]))
