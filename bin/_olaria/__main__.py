"""Casca de repasse do verbo `casa` ao escritor único.

Repassa `criar`, `trocar`, `ensaiar`, `gravar`, `retirar`, `recompor`,
`renomear`, `apagar`, `transitar`, `nomes` e `gerar` ao escritor único sem
validar, normalizar nem reescrever conteúdo. Em `publicar`, o desenho do draw.io
que chega sem imagem ganha uma antes do repasse (`desenho.py`). Mantém `verificar` na camada comum
de verificação e ajuda sob demanda em `ajuda.servir`.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cliente_io.escritor_tipos import ResultadoEscrita

    from .desenho import DesenhoPreparado

_LIMITE_LEITURA_BYTES = 1_048_577
_MARCAS_AJUDA_FLAG = frozenset({"--help", "-h", "--ajuda"})
_MARCAS_AJUDA_PALAVRA = frozenset({"ajuda", "help"})
_ATOS_ESCRITOR = frozenset(
    {
        "criar",
        "trocar",
        "ensaiar",
        "gravar",
        "retirar",
        "recompor",
        "renomear",
        "apagar",
        "transitar",
        "nomes",
        "gerar",
        "publicar",
    }
)
_ATOS_SEM_ENTRADA = frozenset({"retirar", "renomear", "apagar", "transitar", "gerar"})
_ATOS_ENVELOPE = frozenset({"criar", "trocar", "recompor", "ensaiar"})
_ATOS_COM_ALVO = _ATOS_ENVELOPE | {"gravar", "retirar", "transitar"}
_ONDE_GENERICO = "olaria"
_CODIGOS_DE_QUANTIDADE = frozenset({"ficha-abaixo-do-minimo", "ficha-acima-do-maximo"})
# A Olaria conta a falta como {"<propriedade>": n, "minimo": m}; a propriedade vem primeiro.
_RE_PROPRIEDADE_CONTADA = re.compile(r"""["']([a-z0-9_-]+)["']\s*:\s*\d+""")
_RE_CHAVE_HUMANA = re.compile(r"[a-z][a-z0-9-]*:[A-Za-z0-9][A-Za-z0-9._:/@-]*")
_FORMAS_ENSAIAR = frozenset({"criar", "trocar", "recompor"})
_FORMAS_NOMES = frozenset({"abrir", "encerrar"})
_FLAGS_COM_VALOR = frozenset({"--pedido", "--documento", "--formato", "--classe"})
_SECOES_CATALOGO: dict[str, str] = {
    "classes": "shape",
    "shapes": "shape",
    "dicionarios": "dicionario",
    "tipos_de_ligacao": "casa",
    "axiomas": "casa",
    "tipos_de_evento": "casa",
}
_TAM_UUID = 36
_HIFENS_UUID = 4
_MIN_PAR_ASPAS = 2
_POS_DUPLA = 2
_POS_TRIPLA = 3
_PASSO_COM = 3
_SAIDA_USO = 2
# A morada git do verbo casa é a área da casa (o clone da main no host). O escritor
# grava o arquivo ali e não mexe no .git; o documento só chega à main e ao servido
# depois de commitar, empurrar e promover (dt-2061).
_PROXIMO_PUBLICAR_CASA = (
    "gravado só na área da casa; para chegar à main e à busca, rode "
    "dev commitar bancada platafirma-casa <caminho> (mensagem pela entrada padrão; "
    "sem <caminho>, o commit leva também o que outras sessões deixaram pendente), "
    "dev empurrar bancada platafirma-casa e ops promover platafirma-casa"
)
_FORMAS_SEM_PUBLICAR = frozenset({"ensaiar", "gerar"})
_LER_AREA_DA_CASA = "dev ler bancada platafirma-casa "


class Saida:
    """Resultado de execução do verbo casa (código, stdout e stderr)."""

    __slots__ = ("codigo", "stderr", "stdout")

    def __init__(self, codigo: int, stdout: str = "", stderr: str = "") -> None:
        self.codigo = codigo
        self.stdout = stdout
        self.stderr = stderr


def _garantir_lib_no_path() -> None:
    raiz_lib = str(Path(__file__).resolve().parents[2] / "lib")
    if raiz_lib not in sys.path:
        sys.path.insert(0, raiz_lib)


def _pede_ajuda(argv: list[str]) -> bool:
    if not argv:
        return True
    antes_sep = argv[: argv.index("--")] if "--" in argv else argv
    if not antes_sep:
        return False
    primeiro = antes_sep[0]
    if primeiro in _MARCAS_AJUDA_FLAG or primeiro in _MARCAS_AJUDA_PALAVRA:
        return True
    return any(tok in _MARCAS_AJUDA_FLAG for tok in antes_sep)


class _RecusaBordaCasa(Exception):
    """Recusa de borda construída antes do repasse ao escritor único."""

    def __init__(self, recusa: object) -> None:
        super().__init__(str(getattr(recusa, "codigo", "forma-invalida")))
        self.recusa = recusa


def _recusa_ajuda_json(rec: object, *, ato: str = "") -> str:
    import io

    _garantir_lib_no_path()
    from cliente_io.recusa import escrever_lista

    buf = io.StringIO()
    escrever_lista([rec], fluxo=buf, verbo="casa", ato=ato)  # type: ignore[list-item]
    return buf.getvalue()


def _saida_recusa_borda(ato: str, rec: object) -> Saida:
    import io

    _garantir_lib_no_path()
    from cliente_io.recusa import escrever_lista

    buf = io.StringIO()
    rc = escrever_lista([rec], fluxo=buf, verbo="casa", ato=ato)  # type: ignore[list-item]
    return Saida(rc, "", buf.getvalue())


def _codigo_da_recusa(ato: str, err: object) -> str:
    """Código próprio da Olaria, que o escritor guarda no começo da regra, se o verbo o declara."""
    codigo = str(getattr(err, "codigo", "nao-declarado"))
    original, separador, _ = str(getattr(err, "regra", "")).partition(": ")
    if codigo != "conteudo-recusado" or not separador:
        return codigo
    from desfechante import Fatos, resolver

    try:
        declarado = resolver(Fatos("casa", ato, "nenhum", codigo=original)).codigo
    except (OSError, TypeError, ValueError):
        return codigo
    return original if declarado == original else codigo


def _fatos_do_codigo(codigo: str, recebido: str) -> dict[str, str]:
    limpo = recebido.strip()
    if not limpo:
        return {}
    if codigo == "propriedade-com-slug-de-classe":
        slug = limpo.removeprefix("shape:").strip() if limpo.startswith("shape:") else limpo
        return {"propriedade": slug} if slug else {}
    if codigo == "restricao-repetida":
        return {"propriedade": limpo}
    if codigo == "ficha-apontada":
        return {"detalhe": limpo}
    return {}


def _recusou_o_envelope(ato: str, err: object) -> bool:
    """A Olaria não leu o YAML: o escritor traduz esse 400 sem código para `chave-invalida` em `olaria`."""
    return (
        ato in _ATOS_ENVELOPE
        and getattr(err, "codigo", "") == "chave-invalida"
        and getattr(err, "onde", "") == _ONDE_GENERICO
    )


def _ler_envelope(conteudo: bytes | None) -> dict[str, object]:
    if not conteudo:
        return {}
    import yaml

    try:
        dado = yaml.safe_load(conteudo.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError):
        return {}
    return dado if isinstance(dado, dict) else {}


def _partes_do_ponteiro(onde: str) -> list[str]:
    if not onde.startswith("/"):
        return []
    return [p.replace("~1", "/").replace("~0", "~") for p in onde[1:].split("/")]


def _onde_na_chamada(ato: str, codigo: str, onde: str) -> str:
    """Troca o lugar interno da Olaria pelo lugar que quem chamou reconhece no que enviou."""
    if ato not in _ATOS_ENVELOPE:
        return onde
    if onde in ("", _ONDE_GENERICO):
        return f"YAML enviado a casa {ato}"
    if onde == "/fornada":
        return "versão informada na chamada" if codigo.startswith("versao-") else f"casa {ato}"
    partes = _partes_do_ponteiro(onde)
    if len(partes) < _POS_DUPLA or not partes[1].isdigit():
        return onde
    lugar = f"YAML enviado, {partes[0]}, item {int(partes[1]) + 1}"
    return f"{lugar}, {'.'.join(partes[2:])}" if partes[2:] else lugar


def _alvo_do_argv(argv: list[str]) -> tuple[str, str]:
    """Classe e chave dos argumentos já adaptados ao escritor; a chave de lote não nomeia ficha."""
    pos = [t for t in argv[1:] if not t.startswith("-") and not _parece_uuid(t)]
    if pos and pos[0] in _FORMAS_ENSAIAR:
        pos = pos[1:]
    chave = next((t for t in pos if ":" in t), "")
    if chave.endswith(":lote"):
        return "", ""
    classe = next((t for t in pos if ":" not in t), "") or chave.split(":", 1)[0]
    return classe, chave


def _alvo_do_item(envelope: dict[str, object], partes: list[str]) -> tuple[str, str]:
    if len(partes) < _POS_DUPLA or not partes[1].isdigit():
        return "", ""
    itens = envelope.get(partes[0])
    indice = int(partes[1])
    if not isinstance(itens, list) or indice >= len(itens) or not isinstance(itens[indice], dict):
        return "", ""
    item = itens[indice]
    if partes[0] == "classes":
        slug = str(item.get("slug") or "")
        return slug, f"shape:{slug}" if slug else ""
    if partes[0] != "fichas":
        return "", ""
    chave = str(item.get("chave") or "")
    classe = str(item.get("classe") or envelope.get("classe") or "")
    return classe or (chave.split(":", 1)[0] if ":" in chave else ""), chave


def _fatos_da_recusa(
    err: object, codigo: str, argv: list[str], envelope: dict[str, object]
) -> dict[str, str]:
    recebido = str(getattr(err, "recebido", ""))
    classe, chave = _alvo_do_item(envelope, _partes_do_ponteiro(str(getattr(err, "onde", ""))))
    if not classe and not chave:
        classe, chave = _alvo_do_argv(argv)
    if codigo == "alvo-inexistente" and _RE_CHAVE_HUMANA.fullmatch(recebido):
        classe, chave = recebido.split(":", 1)[0], recebido
    fatos = {"classe": classe, "chave": chave}
    if codigo == "envelope-invalido":
        fatos["motivo"] = recebido
    if codigo == "versao-divergente" and argv[:1] == ["gravar"]:
        # O escritor diz na regra a versão que esperava e, se a área da casa difere do ar, manda ler a área.
        fatos["detalhe"] = str(getattr(err, "regra", ""))
        proximo = str(getattr(err, "proximo", ""))
        if proximo.startswith(_LER_AREA_DA_CASA):
            fatos["caminho"] = proximo.removeprefix(_LER_AREA_DA_CASA)
    if codigo == "alvo-inexistente" and argv[:1] == ["gravar"]:
        # A cura do escritor depende do caso: número sem documento ou edição de arquivo que não existe.
        fatos["detalhe"] = str(getattr(err, "cura", "")).rstrip(".")
    achado = _RE_PROPRIEDADE_CONTADA.search(recebido) if codigo in _CODIGOS_DE_QUANTIDADE else None
    if achado is not None:
        fatos["propriedade"] = achado[1]
    return {nome: valor for nome, valor in fatos.items() if valor}


def _fatos_do_desenho(codigo: str, recebido: str, argv: list[str]) -> dict[str, str]:
    """Chave do desenho aberto e o que a Olaria achou, como o número da versão atual."""
    fatos: dict[str, str] = {}
    if "--id" in argv[:-1]:
        fatos["chave"] = f"desenho:{argv[argv.index('--id') + 1]}"
    if codigo in ("versao-divergente", "conteudo-recusado") and recebido:
        fatos["detalhe"] = recebido
    return fatos


def _recusa_traduzida(
    ato: str, err: object, argv: list[str], envelope: dict[str, object]
) -> object:
    from cliente_io.recusa import Recusa

    codigo = "envelope-invalido" if _recusou_o_envelope(ato, err) else _codigo_da_recusa(ato, err)
    onde = str(getattr(err, "onde", f"casa {ato}"))
    fatos = _fatos_do_codigo(codigo, str(getattr(err, "recebido", "")))
    if ato in _ATOS_COM_ALVO:
        fatos = {**_fatos_da_recusa(err, codigo, argv, envelope), **fatos}
    elif ato == "publicar":
        fatos = {**_fatos_do_desenho(codigo, str(getattr(err, "recebido", "")), argv), **fatos}
    return Recusa(
        saida=int(getattr(err, "saida", _SAIDA_USO)),
        codigo=codigo,
        onde=_onde_na_chamada(ato, codigo, onde),
        recebido=str(getattr(err, "recebido", "")),
        regra=str(getattr(err, "regra", "")),
        cura=str(getattr(err, "cura", "")),
        proximo=str(getattr(err, "proximo", "")),
        fatos=fatos,
    )


def _saida_recusa_escrita(
    ato: str, exc: object, argv: list[str] | None = None, conteudo: bytes | None = None
) -> Saida:
    import io

    _garantir_lib_no_path()
    from cliente_io.recusa import escrever_lista

    envelope = _ler_envelope(conteudo) if ato in _ATOS_ENVELOPE else {}
    recusas = [
        _recusa_traduzida(ato, err, argv or [], envelope) for err in getattr(exc, "erros", ())
    ]
    if not recusas:
        return Saida(int(getattr(exc, "saida", _SAIDA_USO)), "", "")
    buf = io.StringIO()
    rc = escrever_lista(recusas, fluxo=buf, verbo="casa", ato=ato)  # type: ignore[arg-type]
    return Saida(rc, "", buf.getvalue())


def _despachar_ajuda(argv: list[str]) -> Saida:
    _garantir_lib_no_path()
    from ajuda.servir import avaliar_pedido_ajuda

    resp = avaliar_pedido_ajuda("casa", argv)
    err_txt = resp.stderr
    if resp.recusa is not None:
        err_txt += _recusa_ajuda_json(resp.recusa)
    return Saida(resp.saida, resp.stdout, err_txt)


def _recusar_ato_desconhecido(ato: str) -> Saida:
    _garantir_lib_no_path()
    from ajuda.servir import construir_recusa_ato

    return Saida(_SAIDA_USO, "", _recusa_ajuda_json(construir_recusa_ato("casa", ato)))


def _prazo_ns_escritor(env: dict[str, str]) -> int:
    prazo_raw = (env.get("PF_PRAZO_S") or "").strip()
    if not prazo_raw:
        return 0
    try:
        valor = float(prazo_raw)
    except ValueError:
        return 0
    if valor <= 0:
        return 0
    import time

    return time.monotonic_ns() + int(valor * 1_000_000_000)


def _ler_stdin_limitado_bruto(*, forcar: bool = False) -> bytes:
    if not forcar and sys.stdin.isatty():
        return b""
    fluxo = getattr(sys.stdin, "buffer", None)
    if fluxo is not None:
        return fluxo.read(_LIMITE_LEITURA_BYTES)
    texto = sys.stdin.read(_LIMITE_LEITURA_BYTES)
    return texto.encode("utf-8")[:_LIMITE_LEITURA_BYTES]


def _ler_arquivo_limitado(caminho: str) -> bytes:
    with open(caminho, "rb") as arq:
        return arq.read(_LIMITE_LEITURA_BYTES)


def _separar_flags_e_pos(
    resto: list[str], *, capturar_yaml: bool
) -> tuple[list[str], list[str], str | None]:
    pos: list[str] = []
    flags: list[str] = []
    caminho: str | None = None
    i = 0
    n = len(resto)
    while i < n:
        tok = resto[i]
        if tok in _FLAGS_COM_VALOR:
            flags.append(tok)
            if i + 1 < n:
                flags.append(resto[i + 1])
                i += 2
            else:
                i += 1
        elif tok == "--com":
            fim = min(i + _PASSO_COM, n)
            flags.extend(resto[i:fim])
            i = fim
        elif capturar_yaml and tok == "-" and caminho is None:
            caminho = "-"
            i += 1
        elif tok.startswith("-") and tok != "-":
            flags.append(tok)
            i += 1
        elif capturar_yaml and caminho is None and tok.endswith((".yaml", ".yml")):
            caminho = tok
            i += 1
        else:
            pos.append(tok)
            i += 1
    return pos, flags, caminho


def _limpar_escalar_yaml(bruto: str) -> str:
    aspas: str | None = None
    fim = len(bruto)
    for i, ch in enumerate(bruto):
        if aspas is not None:
            if ch == aspas:
                aspas = None
        elif ch in ("'", '"'):
            aspas = ch
        elif ch == "#" and (i == 0 or bruto[i - 1].isspace()):
            fim = i
            break
    s = bruto[:fim].strip()
    if len(s) >= _MIN_PAR_ASPAS and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1].strip()
    return s


def _quebrar_par_yaml(texto: str) -> tuple[str, str, bool]:
    eh_item = texto.startswith("- ") or texto == "-"
    miolo = texto[2:].lstrip(" ") if texto.startswith("- ") else ("" if texto == "-" else texto)
    if not miolo:
        return "", "", eh_item
    idx = miolo.find(":")
    if idx <= 0:
        return "", "", eh_item
    if idx + 1 < len(miolo) and not miolo[idx + 1].isspace():
        return "", "", eh_item
    chave = _limpar_escalar_yaml(miolo[:idx])
    valor = _limpar_escalar_yaml(miolo[idx + 1 :])
    return chave, valor, eh_item


def _alvo_de_ficha(chave: str, classe_item: str, classe_padrao: str) -> tuple[str, str]:
    if classe_item:
        cls = classe_item
    elif ":" in chave:
        cls = chave.split(":", 1)[0]
    elif classe_padrao:
        cls = classe_padrao
    else:
        cls = "shape"
    return cls, (chave or f"{cls}:lote")


def _eh_alvo_segredo(par: tuple[str, str]) -> bool:
    return par[0] == "segredo" or par[1].startswith("segredo:")


class _EstadoScannerLote:
    __slots__ = (
        "campo_indent",
        "classe_padrao",
        "classe_topo",
        "item_chv",
        "item_cls",
        "item_indent",
        "primeiro",
        "secao",
        "segredo",
        "topo_chv",
    )

    def __init__(self, classe_padrao: str) -> None:
        self.classe_padrao = classe_padrao
        self.secao = ""
        self.classe_topo = ""
        self.topo_chv = ""
        self.item_indent = -1
        self.campo_indent = -1
        self.item_cls = ""
        self.item_chv = ""
        self.primeiro: tuple[str, str] | None = None
        self.segredo: tuple[str, str] | None = None

    def _registrar(self, par: tuple[str, str]) -> None:
        if self.primeiro is None:
            self.primeiro = par
        if _eh_alvo_segredo(par) and self.segredo is None:
            self.segredo = par

    def fechar_item(self) -> None:
        if self.item_indent < 0:
            return
        if self.secao == "fichas" and (self.item_chv or self.item_cls):
            cls_base = self.classe_topo or self.classe_padrao
            self._registrar(_alvo_de_ficha(self.item_chv, self.item_cls, cls_base))
        elif self.secao in _SECOES_CATALOGO:
            cls_cat = _SECOES_CATALOGO[self.secao]
            slug = self.item_chv or self.item_cls
            self._registrar((cls_cat, f"{cls_cat}:{slug}" if slug else f"{cls_cat}:lote"))
        self.item_indent = -1
        self.campo_indent = -1
        self.item_cls = ""
        self.item_chv = ""

    def fechar_doc(self) -> None:
        self.fechar_item()
        if not self.secao and self.topo_chv:
            cls_base = self.classe_topo or self.classe_padrao
            self._registrar(_alvo_de_ficha(self.topo_chv, "", cls_base))
        self.secao = ""
        self.classe_topo = ""
        self.topo_chv = ""

    def processar_topo(self, chave: str, valor: str) -> None:
        self.fechar_item()
        if chave == "classe" and valor:
            self.classe_topo = valor
            self.secao = ""
        elif chave == "classe" and not valor:
            self.secao = "classe"
        elif chave in _SECOES_CATALOGO or chave == "fichas":
            self.secao = chave
        elif chave == "chave" and valor:
            self.topo_chv = valor
        else:
            self.secao = ""

    def _capturar_campo(self, chave: str, valor: str) -> None:
        if not valor:
            return
        if self.secao == "fichas":
            if chave == "chave":
                self.item_chv = valor
            elif chave == "classe":
                self.item_cls = valor
            return
        if chave in ("slug", "classe"):
            self.item_chv = valor

    def processar_bloco(self, indent: int, chave: str, valor: str, *, eh_item: bool) -> None:
        if self.secao == "classe":
            if not eh_item and chave == "slug" and valor and self.primeiro is None:
                self._registrar(("shape", f"shape:{valor}"))
            return
        if self.secao != "fichas" and self.secao not in _SECOES_CATALOGO:
            return
        if eh_item and (self.item_indent < 0 or indent <= self.item_indent):
            self.fechar_item()
            self.item_indent = indent
            self.campo_indent = indent + _POS_DUPLA if chave else -1
        elif self.item_indent >= 0:
            if eh_item:
                return
            if self.campo_indent < 0 and indent > self.item_indent:
                self.campo_indent = indent
            if indent != self.campo_indent:
                return
        self._capturar_campo(chave, valor)


def _escanear_alvo_lote(stdin_bytes: bytes, classe_padrao: str = "") -> tuple[str, str]:
    """Scanner linear em stdlib para derivar o par `(classe, chave)` do envelope de lote."""
    estado = _EstadoScannerLote(classe_padrao.strip())
    texto = stdin_bytes.decode("utf-8", errors="ignore")
    for raw in texto.splitlines():
        limpa = raw.lstrip(" ")
        if not limpa or limpa.startswith("#"):
            continue
        indent = len(raw) - len(limpa)
        if indent == 0 and limpa.startswith("---"):
            estado.fechar_doc()
            if estado.segredo is not None:
                return estado.segredo
            continue
        chave, valor, eh_item = _quebrar_par_yaml(limpa)
        if indent == 0 and not eh_item:
            if chave:
                estado.processar_topo(chave, valor)
            continue
        estado.processar_bloco(indent, chave, valor, eh_item=eh_item)
        if estado.segredo is not None:
            return estado.segredo
    estado.fechar_doc()
    if estado.segredo is not None:
        return estado.segredo
    if estado.primeiro is not None:
        return estado.primeiro
    cls = estado.classe_padrao or "shape"
    return cls, f"{cls}:lote"


def _parece_uuid(valor: str) -> bool:
    return len(valor) == _TAM_UUID and valor.count("-") == _HIFENS_UUID


def _adaptar_argv_ensaiar(
    pos: list[str],
    flags: list[str],
    stdin_bytes: bytes,
    *,
    tem_entrada: bool,
) -> list[str]:
    if not pos:
        if tem_entrada:
            cls0, chv0 = _escanear_alvo_lote(stdin_bytes)
            return ["ensaiar", "criar", cls0, chv0, *flags]
        return ["ensaiar", *flags]
    if pos[0] in _FORMAS_ENSAIAR:
        forma_alvo, sub_pos = pos[0], pos[1:]
    elif (
        (len(pos) == _POS_TRIPLA and _parece_uuid(pos[2]))
        or (len(pos) == _POS_DUPLA and ":" in pos[0] and _parece_uuid(pos[1]))
    ):
        forma_alvo, sub_pos = "trocar", pos
    elif tem_entrada:
        forma_alvo, sub_pos = "criar", pos
    else:
        return ["ensaiar", *pos, *flags]
    if forma_alvo == "trocar":
        return ["ensaiar", "trocar", *sub_pos, *flags]
    if not sub_pos:
        cls0, chv0 = _escanear_alvo_lote(stdin_bytes)
        return ["ensaiar", forma_alvo, cls0, chv0, *flags]
    if len(sub_pos) == 1:
        if forma_alvo == "recompor" and _parece_uuid(sub_pos[0]):
            cls0, chv0 = _escanear_alvo_lote(stdin_bytes)
            return ["ensaiar", forma_alvo, cls0, chv0, sub_pos[0], *flags]
        if ":" not in sub_pos[0]:
            cls0, chv0 = _escanear_alvo_lote(stdin_bytes, classe_padrao=sub_pos[0])
            return ["ensaiar", forma_alvo, cls0, chv0, *flags]
        return ["ensaiar", forma_alvo, sub_pos[0], *flags]
    if forma_alvo == "recompor" and len(sub_pos) == _POS_DUPLA and ":" not in sub_pos[0] and _parece_uuid(sub_pos[1]):
        _, chv0 = _escanear_alvo_lote(stdin_bytes, classe_padrao=sub_pos[0])
        return ["ensaiar", "recompor", sub_pos[0], chv0, sub_pos[1], *flags]
    return ["ensaiar", forma_alvo, *sub_pos, *flags]


def _adaptar_argv_lote(
    ato: str,
    pos: list[str],
    flags: list[str],
    stdin_bytes: bytes,
    *,
    tem_entrada: bool,
) -> list[str]:
    if ato == "ensaiar":
        return _adaptar_argv_ensaiar(pos, flags, stdin_bytes, tem_entrada=tem_entrada)
    if ato == "criar":
        if not pos and tem_entrada:
            cls0, chv0 = _escanear_alvo_lote(stdin_bytes)
            return ["criar", cls0, chv0, *flags]
        if len(pos) == 1 and ":" not in pos[0] and tem_entrada:
            cls0, chv0 = _escanear_alvo_lote(stdin_bytes, classe_padrao=pos[0])
            return ["criar", cls0, chv0, *flags]
        return ["criar", *pos, *flags]
    return ["trocar", *pos, *flags]


def _preparar_entrada_nomes(resto: list[str]) -> tuple[list[str], bytes | None]:
    pos, flags, _ = _separar_flags_e_pos(resto, capturar_yaml=False)
    if not pos:
        _recusar_arg_ausente_casa("nomes", "<abrir|encerrar> <termo> <chave> <origem>")
    if pos[0] not in _FORMAS_NOMES:
        return ["nomes", *resto], None
    sub_ato = pos[0]
    if len(pos) == _POS_DUPLA and (
        pos[1] == "-" or pos[1].endswith((".json", ".yaml", ".yml"))
    ):
        caminho = pos[1]
        stdin_bytes = (
            _ler_stdin_limitado_bruto(forcar=True)
            if caminho == "-"
            else _ler_arquivo_limitado(caminho)
        )
        return ["nomes", sub_ato, *flags], stdin_bytes
    if len(pos) == 1:
        return ["nomes", sub_ato, *flags], _ler_stdin_limitado_bruto(forcar=False)
    return ["nomes", *resto], None


def _separar_argv_gravar(resto: list[str]) -> tuple[list[str], list[str], str | None, bool]:
    pos: list[str] = []
    flags: list[str] = []
    versao_flag: str | None = None
    versao_sem_valor = False
    i = 0
    n = len(resto)
    while i < n:
        tok = resto[i]
        if tok == "--versao":
            if i + 1 >= n or resto[i + 1].startswith("-") or not resto[i + 1].strip():
                versao_sem_valor = True
                i += 1
            else:
                versao_flag = resto[i + 1].strip()
                i += 2
        elif tok.startswith("--versao="):
            val = tok.split("=", 1)[1].strip()
            if not val:
                versao_sem_valor = True
            else:
                versao_flag = val
            i += 1
        elif tok in _FLAGS_COM_VALOR:
            flags.append(tok)
            if i + 1 < n:
                flags.append(resto[i + 1])
                i += 2
            else:
                i += 1
        elif tok.startswith("-") and tok != "-":
            flags.append(tok)
            i += 1
        else:
            pos.append(tok)
            i += 1
    return pos, flags, versao_flag, versao_sem_valor


def _preparar_argv_gravar(resto: list[str]) -> list[str]:
    _garantir_lib_no_path()
    from cliente_io.escritor_tipos import ErroEscrita, RecusaEscrita

    pos, flags, versao_flag, versao_sem_valor = _separar_argv_gravar(resto)
    if len(pos) == 1 and ":" in pos[0]:
        pos = [pos[0].split(":", 1)[0], pos[0]]
    elif len(pos) == _POS_DUPLA and ":" in pos[0]:
        pos = [pos[0].split(":", 1)[0], pos[0], pos[1]]

    chave_ref = ""
    if len(pos) >= _POS_DUPLA:
        chave_ref = pos[1] if ":" in pos[1] else f"{pos[0]}:{pos[1]}"
    elif len(pos) == 1 and ":" in pos[0]:
        chave_ref = pos[0]
    proximo_chave = f"busca ler {chave_ref}" if chave_ref else "casa gravar --help"

    if versao_sem_valor:
        raise RecusaEscrita(
            ErroEscrita(
                saida=_SAIDA_USO,
                codigo="argumento-ausente",
                onde="casa gravar",
                recebido="--versao",
                regra="verbo:casa#o-que-trava",
                cura=(
                    "Falta o hash git após --versao em casa gravar. "
                    "Passe --versao <sha> ou o hash logo após a chave: "
                    "casa gravar <chave> <sha> (ou casa gravar <classe> <chave> <sha>), "
                    "usando o hash git hexadecimal da primeira linha de busca ler."
                ),
                proximo=proximo_chave,
                validar_catalogo=False,
            )
        )

    if not pos:
        _recusar_arg_ausente_casa("gravar", "<classe>:<chave> <sha_git>", "com o texto em stdin")

    if versao_flag is not None and len(pos) == _POS_DUPLA:
        pos.append(versao_flag)

    versao_cand = versao_flag or (pos[2] if len(pos) >= _POS_TRIPLA else None)
    if versao_cand and _parece_uuid(versao_cand):
        chave_txt = chave_ref or "<chave>"
        raise RecusaEscrita(
            ErroEscrita(
                saida=_SAIDA_USO,
                codigo="versao-invalida",
                onde="casa gravar",
                recebido=versao_cand,
                regra="verbo:casa#o-que-trava",
                cura=(
                    "casa gravar recebeu UUIDv7 de ficha (usado em casa trocar), "
                    f"mas espera o hash git hexadecimal da primeira linha de busca ler {chave_txt} «versão <sha>». "
                    f"Use casa gravar {chave_txt} <sha> (ou --versao <sha>) com o texto em stdin."
                ),
                proximo=proximo_chave,
                validar_catalogo=False,
            )
        )
    return ["gravar", *pos, *flags]


def _recusar_arg_ausente_casa(ato: str, argumento: str, formato: str = "") -> None:
    _garantir_lib_no_path()
    from ajuda.servir import construir_recusa_argumento_ausente

    raise _RecusaBordaCasa(
        construir_recusa_argumento_ausente("casa", ato, argumento, formato=formato, onde=f"casa {ato}")
    )


def _validar_yaml_ensaiar(stdin_bytes: bytes) -> None:
    _garantir_lib_no_path()
    from cliente_io.recusa import Recusa

    if not stdin_bytes.strip():
        raise _RecusaBordaCasa(
            Recusa(saida=_SAIDA_USO, codigo="yaml-ausente", onde="casa ensaiar", recebido="")
        )
    try:
        texto = stdin_bytes.decode("utf-8")
    except UnicodeDecodeError as exc_utf:
        raise _RecusaBordaCasa(
            Recusa(saida=_SAIDA_USO, codigo="yaml-invalido", onde="casa ensaiar", recebido=str(exc_utf)[:200])
        ) from None
    import yaml

    try:
        docs = list(yaml.safe_load_all(texto))
    except yaml.YAMLError as exc_yaml:
        raise _RecusaBordaCasa(
            Recusa(saida=_SAIDA_USO, codigo="yaml-invalido", onde="casa ensaiar", recebido=str(exc_yaml)[:200])
        ) from None
    nao_nulos = [doc for doc in docs if doc is not None]
    if not nao_nulos:
        raise _RecusaBordaCasa(
            Recusa(saida=_SAIDA_USO, codigo="yaml-ausente", onde="casa ensaiar", recebido="")
        )
    if not all(isinstance(doc, (dict, list)) for doc in nao_nulos):
        raise _RecusaBordaCasa(
            Recusa(saida=_SAIDA_USO, codigo="yaml-invalido", onde="casa ensaiar", recebido=texto[:200])
        )


def _preparar_entrada_escritor(ato: str, resto: list[str]) -> tuple[list[str], bytes | None]:
    if ato in _ATOS_SEM_ENTRADA:
        if ato in ("renomear", "apagar", "transitar", "retirar"):
            pos_sem, _, _ = _separar_flags_e_pos(resto, capturar_yaml=False)
            if not pos_sem:
                args_ato = {
                    "renomear": ("<classe> <chave> <nova-chave>", "classe, chave atual e nova chave"),
                    "apagar": ("<chave> <versao>", "UUIDv7 da ficha"),
                    "transitar": ("<chave> <estado>", "novo estado da ficha"),
                    "retirar": ("<chave> <versao>", "--motivo <texto>"),
                }
                arg_nome, fmt = args_ato[ato]
                _recusar_arg_ausente_casa(ato, arg_nome, fmt)
        return [ato, *resto], None
    if ato == "gravar":
        return _preparar_argv_gravar(resto), _ler_stdin_limitado_bruto(forcar=False)
    if ato == "nomes":
        return _preparar_entrada_nomes(resto)
    if ato == "publicar":
        if not resto:
            _recusar_arg_ausente_casa("publicar", "--tipo <figura|diagrama> --titulo <texto>", "com o SVG, o <mxfile> ou as células do draw.io em stdin")
        return ["publicar", *resto], _ler_stdin_limitado_bruto(forcar=False)
    pos, flags, caminho_yaml = _separar_flags_e_pos(resto, capturar_yaml=True)
    if caminho_yaml is not None and caminho_yaml != "-":
        stdin_bytes = _ler_arquivo_limitado(caminho_yaml)
        tem_entrada = True
    elif caminho_yaml == "-":
        stdin_bytes = _ler_stdin_limitado_bruto(forcar=True)
        tem_entrada = True
    else:
        stdin_bytes = _ler_stdin_limitado_bruto(forcar=False)
        tem_entrada = bool(stdin_bytes)
    if not pos and not tem_entrada:
        args_entrada = {
            "criar": ("<arquivo.yaml|->", "YAML da ficha ou classe"),
            "trocar": ("<chave> <versao>", "com YAML em arquivo ou stdin"),
            "recompor": ("<classe> <versao>", "com YAML em arquivo ou stdin"),
            "ensaiar": ("<arquivo.yaml|->", "YAML a validar sem gravar"),
        }
        if ato in args_entrada:
            arg_nome, fmt = args_entrada[ato]
            _recusar_arg_ausente_casa(ato, arg_nome, fmt)
    if ato == "ensaiar" and tem_entrada:
        _validar_yaml_ensaiar(stdin_bytes)
    if ato == "recompor":
        return ["recompor", *pos, *flags], stdin_bytes
    return _adaptar_argv_lote(ato, pos, flags, stdin_bytes, tem_entrada=tem_entrada), stdin_bytes


def _documentos_movidos(res: ResultadoEscrita) -> list[dict[str, str]]:
    return res.detalhe.get("documentos") or [] if isinstance(res.detalhe, dict) else []


def _falta_publicar(res: ResultadoEscrita) -> bool:
    """A escrita mudou arquivo da casa que ainda não está commitado nem no ar."""
    if res.forma == "publicar":
        return isinstance(res.detalhe, dict) and bool(res.detalhe.get("golden"))
    if res.forma == "renomear":
        return bool(_documentos_movidos(res))
    return (
        res.morada == "git"
        and res.alterou
        and not res.ensaiado
        and res.forma not in _FORMAS_SEM_PUBLICAR
    )


def _texto_resultado(res: ResultadoEscrita) -> str:
    """Primeira linha do resultado e, na morada git que mudou, o caminho até a main."""
    if res.forma == "publicar" and isinstance(res.detalhe, dict) and res.detalhe.get("url"):
        det = res.detalhe
        meta = (
            f"chave: desenho:{det.get('id', '')} · versão: {det.get('versao', 1)} "
            f"· tipo: {det.get('tipo', 'figura')} · formato: {det.get('formato', 'html')}"
        )
        if det.get("ficha"):
            meta += f" · ficha: {det['ficha']}"
        saida = f"{det['url']}\n{meta}\n"
        avisos_pub = det.get("avisos")
        saida += "".join(f"aviso: {a}\n" for a in avisos_pub or ())
        if _falta_publicar(res):
            saida += f"golden: {det['golden']}\nproximo: {_PROXIMO_PUBLICAR_CASA}\n"
        return saida
    linha = res.primeira_linha() + "\n"
    # Os avisos da Olaria (como o que um trocar sem _remendo apaga da ficha) logo abaixo da primeira linha,
    # no formato `aviso:` dos outros verbos (2026.0039.iface).
    avisos = res.detalhe.get("avisos") if isinstance(res.detalhe, dict) else None
    linha += "".join(f"aviso: {a}\n" for a in avisos or ())
    linha += "".join(f"documento: {d['de']} → {d['para']}\n" for d in _documentos_movidos(res))
    return f"{linha}proximo: {_PROXIMO_PUBLICAR_CASA}\n" if _falta_publicar(res) else linha


def _recibo_json(res: ResultadoEscrita, preparado: DesenhoPreparado | None) -> str:
    """Recibo de `--json`, com o que ainda falta para o documento chegar ao ar."""
    import json

    dados = res.como_dict()
    if preparado is not None:
        dados |= preparado.campos_do_recibo()
    if _falta_publicar(res):
        dados["proximo"] = _PROXIMO_PUBLICAR_CASA
    return json.dumps(dados, ensure_ascii=False) + "\n"


def _despachar_escritor(ato: str, resto: list[str], env: dict[str, str]) -> Saida:
    _garantir_lib_no_path()
    from cliente_io.escritor import OpcoesRepasse, repassar_escrita
    from cliente_io.escritor_borda import desligar_core_dump, ler_token_descritor
    from cliente_io.escritor_tipos import ContextoEscrita, ErroEscrita, RecusaEscrita
    from cliente_io.recusa import Recusa

    desligar_core_dump()
    prazo_ns = _prazo_ns_escritor(env)
    preparado: DesenhoPreparado | None = None
    try:
        argv_escritor, stdin_bytes = _preparar_entrada_escritor(ato, resto)
        if ato == "publicar":
            from .desenho import preparar

            preparado = preparar(argv_escritor, stdin_bytes or b"", env)
            argv_escritor, stdin_bytes = preparado.argv, preparado.conteudo
    except _RecusaBordaCasa as exc:
        return _saida_recusa_borda(ato, exc.recusa)
    except Recusa as exc:
        return _saida_recusa_borda(ato, exc)
    except RecusaEscrita as exc:
        return _saida_recusa_escrita(ato, exc)
    except OSError as exc:
        rec = RecusaEscrita(
            ErroEscrita(
                saida=_SAIDA_USO,
                codigo="arquivo-ilegivel",
                onde="arquivo",
                recebido=str(exc.filename or ""),
                regra="O caminho do arquivo precisa existir e ser legível.",
                cura=f"Confira o caminho informado: {exc}",
                proximo=f"casa {ato} --help",
                validar_catalogo=False,
            )
        )
        return _saida_recusa_escrita(ato, rec)

    try:
        token = ler_token_descritor()
        ctx = ContextoEscrita(
            verbo="casa",
            cadeira="",
            sujeito=env.get("PF_SUJEITO") or "",
            sessao_id=env.get("PF_SESSAO") or "",
            ordem_id=env.get("PF_ORDEM_ID") or env.get("PF_SESSAO") or "",
            card=env.get("PF_CARD") or "",
            prazo_ns=prazo_ns,
            token=token,
        )
        sock_env = (env.get("PF_ESCRITOR_SOCKET") or "").strip()
        opcoes = OpcoesRepasse(socket_path=Path(sock_env) if sock_env else None)
        res = repassar_escrita("casa", argv_escritor, stdin_bytes, contexto=ctx, opcoes=opcoes)
    except RecusaEscrita as exc:
        return _saida_recusa_escrita(ato, exc, argv_escritor, stdin_bytes)

    if "--json" in argv_escritor:
        return Saida(0, _recibo_json(res, preparado), "")
    if res.forma == "gerar":
        fornada_id = res.fornada or "?"
        modelo = res.modelo or ""
        if modelo and not modelo.endswith("\n"):
            modelo += "\n"
        return Saida(0, f"# shape · fornada {fornada_id} · modelo\n{modelo}", "")
    recibo = preparado.linhas_do_recibo() if preparado is not None else ""
    return Saida(0, _texto_resultado(res) + recibo, "")


def _verificar_casa(resto: list[str], env: dict[str, str] | None = None) -> Saida:
    """Encaminha `casa verificar …` à camada comum em `lib/verificador`."""
    import io

    _garantir_lib_no_path()
    from verificador import executar as executar_verificador

    out = io.StringIO()
    err = io.StringIO()
    rc = executar_verificador("casa", resto, stdout=out, stderr=err, env=env)
    return Saida(rc, out.getvalue(), err.getvalue())


def executar(argv: list[str], env: dict[str, str] | None = None, *, prog: str | None = None) -> Saida:
    """Executa uma chamada do verbo `casa` e devolve `Saida` sem escrever nos fluxos."""
    del prog
    env_map = dict(os.environ if env is None else env)
    if _pede_ajuda(argv):
        return _despachar_ajuda(argv)
    ato, resto = argv[0], list(argv[1:])
    if ato == "verificar":
        return _verificar_casa(resto, env_map)
    if ato in _ATOS_ESCRITOR:
        return _despachar_escritor(ato, resto, env_map)
    return _recusar_ato_desconhecido(ato)


def main(argv: list[str] | None = None, *, prog: str | None = None) -> int:
    """Ponto de entrada CLI do verbo `casa`."""
    saida = executar(list(sys.argv[1:] if argv is None else argv), prog=prog)
    for fluxo in (sys.stdout, sys.stderr):
        if hasattr(fluxo, "reconfigure"):
            fluxo.reconfigure(encoding="utf-8")
    if saida.stdout:
        sys.stdout.write(saida.stdout)
        sys.stdout.flush()
    if saida.stderr:
        sys.stderr.write(saida.stderr)
        sys.stderr.flush()
    return saida.codigo


if __name__ == "__main__":
    raise SystemExit(main())
