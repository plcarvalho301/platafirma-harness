"""Casca de repasse do verbo `casa` ao escritor único (card #4913).

Repassa `criar`, `trocar`, `ensaiar`, `gravar` e `retirar` ao escritor único sem
validar, normalizar nem reescrever conteúdo. Mantém `verificar` na camada comum de
verificação, ajuda sob demanda em `ajuda.servir`, e os seis atos ainda fora do
escritor (`recompor`, `renomear`, `apagar`, `transitar`, `nomes`, `gerar`) no
caminho HTTP legado com carregamento restrito a esse ramo.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_LIMITE_LEITURA_BYTES = 1_048_577
_MARCAS_AJUDA_FLAG = frozenset({"--help", "-h", "--ajuda"})
_MARCAS_AJUDA_PALAVRA = frozenset({"ajuda", "help"})
_ATOS_ESCRITOR = frozenset({"criar", "trocar", "ensaiar", "gravar", "retirar"})
_ATOS_LEGADOS = frozenset({"recompor", "renomear", "apagar", "transitar", "nomes", "gerar"})
_ATOS_LEGADOS_ESCRITA = frozenset({"recompor", "renomear", "apagar", "transitar", "nomes"})
_FORMAS_ENSAIAR = frozenset({"criar", "trocar", "recompor"})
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


def _recusa_ajuda_json(rec: object) -> str:
    import io

    _garantir_lib_no_path()
    from cliente_io.recusa import escrever_lista

    buf = io.StringIO()
    escrever_lista([rec], fluxo=buf)  # type: ignore[list-item]
    return buf.getvalue()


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


def _separar_entrada_yaml(resto: list[str]) -> tuple[list[str], list[str], str | None]:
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
        elif tok == "-":
            if caminho is None:
                caminho = "-"
            else:
                pos.append(tok)
            i += 1
        elif tok.startswith("-"):
            flags.append(tok)
            i += 1
        elif caminho is None and tok.endswith((".yaml", ".yml")):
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
            if chave == "slug" and valor:
                self._registrar(("shape", f"shape:{valor}"))
            return
        if self.secao != "fichas" and self.secao not in _SECOES_CATALOGO:
            return
        if eh_item and (self.item_indent < 0 or indent <= self.item_indent):
            self.fechar_item()
            self.item_indent = indent
            self.campo_indent = indent + _POS_DUPLA if chave else -1
        elif self.item_indent >= 0:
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
    elif tem_entrada:
        forma_alvo, sub_pos = "criar", pos
    else:
        return ["ensaiar", *pos, *flags]
    if not sub_pos:
        cls0, chv0 = _escanear_alvo_lote(stdin_bytes)
        return ["ensaiar", forma_alvo, cls0, chv0, *flags]
    if len(sub_pos) == 1:
        if forma_alvo in ("trocar", "recompor") and _parece_uuid(sub_pos[0]):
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
    if not pos and tem_entrada:
        cls0, chv0 = _escanear_alvo_lote(stdin_bytes)
        return ["trocar", cls0, chv0, *flags]
    return ["trocar", *pos, *flags]


def _preparar_entrada_escritor(ato: str, resto: list[str]) -> tuple[list[str], bytes]:
    if ato == "retirar":
        return ["retirar", *resto], b""
    if ato == "gravar":
        return ["gravar", *resto], _ler_stdin_limitado_bruto(forcar=False)
    pos, flags, caminho_yaml = _separar_entrada_yaml(resto)
    if caminho_yaml is not None and caminho_yaml != "-":
        stdin_bytes = _ler_arquivo_limitado(caminho_yaml)
        tem_entrada = True
    elif caminho_yaml == "-":
        stdin_bytes = _ler_stdin_limitado_bruto(forcar=True)
        tem_entrada = True
    else:
        stdin_bytes = _ler_stdin_limitado_bruto(forcar=False)
        tem_entrada = bool(stdin_bytes)
    return _adaptar_argv_lote(ato, pos, flags, stdin_bytes, tem_entrada=tem_entrada), stdin_bytes


def _despachar_escritor(ato: str, resto: list[str], env: dict[str, str]) -> Saida:
    _garantir_lib_no_path()
    from cliente_io.escritor import OpcoesRepasse, repassar_escrita
    from cliente_io.escritor_borda import desligar_core_dump, ler_token_descritor
    from cliente_io.escritor_tipos import ContextoEscrita, ErroEscrita, RecusaEscrita

    desligar_core_dump()
    try:
        argv_escritor, stdin_bytes = _preparar_entrada_escritor(ato, resto)
    except OSError as exc:
        rec = RecusaEscrita(
            ErroEscrita(
                saida=_SAIDA_USO,
                codigo="arquivo-ilegivel",
                onde="arquivo",
                recebido=str(exc.filename or ""),
                regra="O caminho do arquivo YAML precisa existir e ser legível.",
                cura=f"Confira o caminho informado: {exc}",
                proximo=f"casa {ato} --help",
                validar_catalogo=False,
            )
        )
        return Saida(_SAIDA_USO, "", rec.como_linha_json() + "\n")

    try:
        token = ler_token_descritor()
        ctx = ContextoEscrita(
            verbo="casa",
            cadeira="",
            sujeito=env.get("PF_SUJEITO") or "",
            sessao_id=env.get("PF_SESSAO") or "",
            ordem_id=env.get("PF_ORDEM_ID") or env.get("PF_SESSAO") or "",
            card=env.get("PF_CARD") or "",
            prazo_ns=_prazo_ns_escritor(env),
            token=token,
        )
        sock_env = (env.get("PF_ESCRITOR_SOCKET") or "").strip()
        opcoes = OpcoesRepasse(socket_path=Path(sock_env) if sock_env else None)
        res = repassar_escrita("casa", argv_escritor, stdin_bytes, contexto=ctx, opcoes=opcoes)
    except RecusaEscrita as exc:
        return Saida(exc.saida, "", exc.como_linha_json() + "\n")

    if "--json" in argv_escritor:
        import json

        return Saida(0, json.dumps(res.como_dict(), ensure_ascii=False) + "\n", "")
    return Saida(0, res.primeira_linha() + "\n", "")


def _verificar_casa(resto: list[str]) -> Saida:
    """Encaminha `casa verificar …` à camada comum em `lib/verificador`."""
    import io

    _garantir_lib_no_path()
    from verificador import executar as executar_verificador

    out = io.StringIO()
    err = io.StringIO()
    rc = executar_verificador("casa", resto, stdout=out, stderr=err)
    return Saida(rc, out.getvalue(), err.getvalue())


# ---------------------------------------------------------------------------
# Caminho HTTP legado para os seis atos ainda fora do escritor único
# (recompor, renomear, apagar, transitar, nomes e gerar).
# ---------------------------------------------------------------------------


class _UsoLegado(Exception):
    """Erro de uso nos seis atos HTTP legados."""

    def __init__(
        self,
        mensagem: str,
        *,
        codigo: str = "uso-invalido",
        onde: str = "chamada",
        recebido: object = "",
        regra: str | None = None,
        proximo: str = "casa --help",
    ) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.onde = onde
        self.recebido = recebido
        self.regra = regra or "A chamada segue a gramática e a forma posicional de `casa`."
        self.proximo = proximo


def _e_entrada_yaml(argumento: str) -> bool:
    return argumento == "-" or argumento.endswith((".yaml", ".yml"))


def _extrair_pedido_legado(args: list[str], ato: str, e_uuid7: object) -> tuple[list[str], str]:
    out: list[str] = []
    pedido = ""
    i = 0
    while i < len(args):
        if args[i] == "--pedido":
            if i + 1 >= len(args) or not e_uuid7(args[i + 1]):  # type: ignore[operator]
                raise _UsoLegado(
                    "`--pedido` exige um uuid v7 válido.",
                    codigo="pedido-invalido",
                    onde="--pedido",
                    recebido=args[i + 1] if i + 1 < len(args) else "",
                    regra="O identificador de `--pedido` é um uuid v7 válido.",
                    proximo=f"casa {ato} --help",
                )
            pedido = args[i + 1]
            i += 2
        else:
            out.append(args[i])
            i += 1
    return out, pedido


def _ler_arquivo_texto_legado(caminho: str, proximo: str) -> str:
    try:
        bruto = _ler_arquivo_limitado(caminho)
        return bruto.decode("utf-8")
    except (OSError, UnicodeDecodeError) as erro:
        raise _UsoLegado(
            f"não consegui ler {caminho}: {erro}",
            codigo="arquivo-ilegivel",
            onde="arquivo",
            recebido=caminho,
            regra="O caminho do arquivo YAML precisa existir e ser legível em UTF-8.",
            proximo=proximo,
        ) from erro


def _ler_yaml_legado(caminho: str | None, *, proximo: str) -> str:
    if caminho is not None and caminho != "-":
        return _ler_arquivo_texto_legado(caminho, proximo)
    bruto = _ler_stdin_limitado_bruto(forcar=(caminho == "-"))
    if bruto:
        try:
            texto = bruto.decode("utf-8")
        except UnicodeDecodeError as erro:
            raise _UsoLegado(
                f"entrada inválida em UTF-8: {erro}",
                codigo="uso-invalido",
                onde="entrada",
                recebido="<stdin>",
                proximo=proximo,
            ) from erro
        if texto.strip():
            return texto
    raise _UsoLegado(
        "falta o arquivo `.yaml` (ou YAML pela entrada padrão).",
        codigo="yaml-ausente",
        onde="entrada",
        recebido="(vazio)",
        regra="O conteúdo YAML entra por caminho `.yaml` ou pela entrada padrão.",
        proximo=proximo,
    )


def _ler_lote_nomes(caminho: str, sub: str) -> list[dict]:
    import json

    proximo = f"casa nomes {sub} --help"
    if caminho == "-":
        texto = _ler_stdin_limitado_bruto(forcar=True).decode("utf-8", errors="replace")
    else:
        texto = _ler_arquivo_texto_legado(caminho, proximo)
    if not texto.strip():
        raise _UsoLegado(
            "entrada de nomes vazia",
            codigo="uso-invalido",
            onde="entrada",
            recebido="(vazio)",
            proximo=proximo,
        )
    try:
        dados = json.loads(texto)
    except ValueError:
        try:
            import yaml  # type: ignore[import-not-found]

            dados = yaml.safe_load(texto)
        except (ImportError, ValueError, OSError) as erro:
            raise _UsoLegado(
                f"não consegui ler o lote de nomes: {erro}",
                codigo="uso-invalido",
                onde="entrada",
                recebido=caminho,
                proximo=proximo,
            ) from erro
    if isinstance(dados, dict) and isinstance(dados.get("nomes"), list):
        dados = dados["nomes"]
    if not isinstance(dados, list) or not dados or not all(isinstance(x, dict) for x in dados):
        raise _UsoLegado(
            "o lote de nomes deve ser uma lista não vazia de objetos",
            codigo="uso-invalido",
            onde="entrada",
            recebido=caminho,
            proximo=proximo,
        )
    return dados


def _legado_recompor(cliente: object, args: list[str], *, pedido: str, como_json: bool) -> Saida:
    from . import saida as sd
    from .cliente import PrazoAcabou, e_uuid7, novo_id

    if any(a.startswith("--") for a in args):
        flag = next(a for a in args if a.startswith("--"))
        raise _UsoLegado(f"recompor: opção desconhecida {flag}", onde="flag", recebido=flag, proximo="casa recompor --help")
    if len(args) < _POS_DUPLA or len(args) > _POS_TRIPLA:
        classe_sug = args[0] if args and not _e_entrada_yaml(args[0]) else "<classe>"
        raise _UsoLegado(
            "recompor exige `<classe> <versao> [<arquivo.yaml>]` em posição.",
            codigo="versao-ausente",
            onde="versao",
            recebido=" ".join(args) or "(vazio)",
            regra="Chamada a `recompor` sem `<versao>` em posição, ou com `<versao>` que não é uuid v7, para antes da Olaria.",
            proximo=f"busca ler shape:{classe_sug} --fichas",
        )
    classe, versao = args[0], args[1]
    if not e_uuid7(versao):
        raise _UsoLegado(
            f"`{versao}` não é um uuid v7 de versão lida.",
            codigo="versao-invalida",
            onde="versao",
            recebido=versao,
            regra="Chamada a `recompor` sem `<versao>` em posição, ou com `<versao>` que não é uuid v7, para antes da Olaria.",
            proximo=f"busca ler shape:{classe} --fichas",
        )
    caminho = args[2] if len(args) == _POS_TRIPLA else None
    if caminho is not None and not _e_entrada_yaml(caminho):
        raise _UsoLegado(
            "o caminho da mudança em recompor precisa ser `.yaml`",
            onde="arquivo",
            recebido=caminho,
            proximo=f"casa recompor {classe} {versao} <arquivo.yaml>",
        )
    texto = _ler_yaml_legado(caminho, proximo=f"casa recompor {classe} {versao} <arquivo.yaml>")
    if not cliente.sujeito:  # type: ignore[attr-defined]
        return sd.ambiente_incompleto("PF_SUJEITO")
    pedido_id = pedido or novo_id()
    try:
        r = cliente.recompor(texto, versao, pedido_id)  # type: ignore[attr-defined]
    except PrazoAcabou:
        return sd.desfecho_indeterminavel("recompor", cliente.prazo_s, pedido_id, como_json=como_json)  # type: ignore[attr-defined]
    return sd.traduzir("recompor", r.status, r.corpo, como_json=como_json, fornada=pedido_id)


def _legado_renomear(cliente: object, args: list[str], *, pedido: str, como_json: bool) -> Saida:
    from . import saida as sd
    from .cliente import PrazoAcabou, novo_id

    classe: str | None = None
    pos: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--classe":
            if i + 1 >= len(args) or not args[i + 1].strip():
                raise _UsoLegado("--classe quer o slug da classe", onde="classe", recebido="", proximo="casa renomear <classe> <chave> <nova_chave>")
            classe = args[i + 1]
            i += 2
        elif args[i].startswith("--"):
            raise _UsoLegado(f"renomear: opção desconhecida {args[i]}", onde="flag", recebido=args[i], proximo="casa renomear --help")
        else:
            pos.append(args[i])
            i += 1
    if len(pos) == _POS_TRIPLA and classe is None:
        classe, chave, nova_chave = pos[0], pos[1], pos[2]
    elif len(pos) == _POS_DUPLA and classe:
        chave, nova_chave = pos[0], pos[1]
    else:
        raise _UsoLegado("renomear exige `<classe> <chave> <nova_chave>`", onde="args", recebido=" ".join(args), proximo="casa renomear <classe> <chave> <nova_chave>")
    if not all(x.strip() for x in (classe, chave, nova_chave)):
        raise _UsoLegado("classe, chave e nova_chave não podem ser vazias", onde="args", recebido=" ".join(args), proximo="casa renomear <classe> <chave> <nova_chave>")
    if not cliente.sujeito:  # type: ignore[attr-defined]
        return sd.ambiente_incompleto("PF_SUJEITO")
    pedido_id = pedido or novo_id()
    try:
        r = cliente.renomear(chave, nova_chave, pedido_id, origem="casa renomear", classe=classe)  # type: ignore[attr-defined]
    except PrazoAcabou:
        return sd.desfecho_indeterminavel("renomear", cliente.prazo_s, pedido_id, como_json=como_json)  # type: ignore[attr-defined]
    return sd.traduzir("renomear", r.status, r.corpo, como_json=como_json, fornada=pedido_id)


def _legado_apagar(cliente: object, args: list[str], *, pedido: str, como_json: bool) -> Saida:
    from . import saida as sd
    from .cliente import PrazoAcabou, novo_id

    forma = "casa apagar <classe> <chave> <motivo> [--com <classe> <chave>]..."
    corte = args.index("--com") if "--com" in args else len(args)
    cabeca, resto = args[:corte], args[corte:]
    outra = next((a for a in cabeca if a.startswith("--")), None) or next(
        (a for a in resto if a.startswith("--") and a != "--com"),
        None,
    )
    if outra:
        raise _UsoLegado(f"apagar: opção desconhecida {outra}", onde="flag", recebido=outra, proximo=forma)
    if len(cabeca) < _POS_TRIPLA or not cabeca[0].strip() or not cabeca[1].strip() or not " ".join(cabeca[2:]).strip():
        raise _UsoLegado("apagar exige `<classe> <chave> <motivo>`, com o motivo antes de qualquer `--com`", onde="args", recebido=" ".join(args), proximo=forma)
    com: list[tuple[str, str]] = []
    i = 0
    while i < len(resto):
        grupo = resto[i + 1 : i + _PASSO_COM]
        if resto[i] != "--com" or len(grupo) < _POS_DUPLA or any(not x.strip() or x.startswith("--") for x in grupo):
            raise _UsoLegado("`--com` leva `<classe> <chave>`", onde="--com", recebido=" ".join(resto[i : i + _PASSO_COM]), proximo=forma)
        com.append((grupo[0], grupo[1]))
        i += _PASSO_COM
    if not cliente.sujeito:  # type: ignore[attr-defined]
        return sd.ambiente_incompleto("PF_SUJEITO")
    classe, chave, motivo = cabeca[0], cabeca[1], " ".join(cabeca[2:]).strip()
    pedido_id = pedido or novo_id()
    try:
        r = cliente.apagar(chave, motivo, pedido_id, origem="casa apagar", classe=classe, com=com)  # type: ignore[attr-defined]
    except PrazoAcabou:
        return sd.desfecho_indeterminavel("apagar", cliente.prazo_s, pedido_id, como_json=como_json)  # type: ignore[attr-defined]
    return sd.traduzir("apagar", r.status, r.corpo, como_json=como_json, fornada=pedido_id)


def _legado_transitar(cliente: object, args: list[str], *, pedido: str, como_json: bool) -> Saida:
    from . import saida as sd
    from .cliente import PrazoAcabou, novo_id

    forma = "casa transitar <classe> <chave> <estado>"
    outra = next((a for a in args if a.startswith("--")), None)
    if outra:
        raise _UsoLegado(f"transitar: opção desconhecida {outra}", onde="flag", recebido=outra, proximo=forma)
    if len(args) != _POS_TRIPLA or not all(a.strip() for a in args):
        raise _UsoLegado("transitar exige `<classe> <chave> <estado>`", onde="args", recebido=" ".join(args), proximo=forma)
    if not cliente.sujeito:  # type: ignore[attr-defined]
        return sd.ambiente_incompleto("PF_SUJEITO")
    pedido_id = pedido or novo_id()
    try:
        r = cliente.transitar(args[0], args[1], args[2], pedido_id, origem="casa transitar")  # type: ignore[attr-defined]
    except PrazoAcabou:
        return sd.desfecho_indeterminavel("transitar", cliente.prazo_s, pedido_id, como_json=como_json)  # type: ignore[attr-defined]
    return sd.traduzir("transitar", r.status, r.corpo, como_json=como_json, fornada=pedido_id)


def _legado_nomes(cliente: object, args: list[str], *, pedido: str, como_json: bool) -> Saida:
    from . import saida as sd
    from .cliente import novo_id

    if not args or args[0] not in ("abrir", "encerrar"):
        raise _UsoLegado("nomes exige o sub-ato `abrir` ou `encerrar`", onde="sub-ato", recebido=args[0] if args else "", proximo="casa nomes abrir <termo> <chave> <origem>")
    sub, resto = args[0], args[1:]
    if any(a.startswith("--") for a in resto):
        flag = next(a for a in resto if a.startswith("--"))
        raise _UsoLegado(f"nomes {sub}: opção desconhecida {flag}", onde="flag", recebido=flag, proximo=f"casa nomes {sub} --help")
    if len(resto) == 1 and (resto[0] == "-" or resto[0].endswith((".json", ".yaml", ".yml"))):
        itens = _ler_lote_nomes(resto[0], sub)
    elif sub == "abrir":
        if len(resto) != _POS_TRIPLA:
            raise _UsoLegado("nomes abrir exige `<termo> <chave> <origem>` (ou um arquivo .json/.yaml ou `-`)", onde="args", recebido=" ".join(resto), proximo="casa nomes abrir <termo> <chave> <origem>")
        itens = [{"termo": resto[0], "chave": resto[1], "origem": resto[2]}]
    else:
        if len(resto) != _POS_DUPLA:
            raise _UsoLegado("nomes encerrar exige `<termo> <chave>` (ou um arquivo .json/.yaml ou `-`)", onde="args", recebido=" ".join(resto), proximo="casa nomes encerrar <termo> <chave>")
        itens = [{"termo": resto[0], "chave": resto[1]}]
    fornada_id = pedido or novo_id()
    r = cliente.nomes(sub, itens, fornada_id, origem=f"casa nomes {sub}")  # type: ignore[attr-defined]
    return sd.traduzir("nomes", r.status, r.corpo, como_json=como_json, fornada=fornada_id)


def _legado_gerar(cliente: object, args: list[str], *, como_json: bool) -> Saida:
    from . import saida as sd

    if args:
        raise _UsoLegado("gerar não recebe argumento", onde="args", recebido=" ".join(args), proximo="casa gerar")
    r = cliente.gerar()  # type: ignore[attr-defined]
    return sd.traduzir("gerar", r.status, r.corpo, como_json=como_json)


def _invocar_legado(
    ato: str,
    cliente: object,
    args: list[str],
    *,
    pedido: str,
    como_json: bool,
) -> Saida:
    if ato == "gerar":
        return _legado_gerar(cliente, args, como_json=como_json)
    handlers = {
        "recompor": _legado_recompor,
        "renomear": _legado_renomear,
        "apagar": _legado_apagar,
        "transitar": _legado_transitar,
        "nomes": _legado_nomes,
    }
    return handlers[ato](cliente, args, pedido=pedido, como_json=como_json)


def _despachar_legado(ato: str, resto: list[str], env: dict[str, str], *, do_processo: bool) -> Saida:
    from . import saida as sd
    from .cliente import (
        AmbienteIncompleto,
        Cliente,
        PrazoAcabou,
        SemConexao,
        SemResposta,
        e_uuid7,
        preencher_do_cofre,
    )

    if do_processo:
        preencher_do_cofre(env)
    args = [a for a in resto if a != "--json"]
    como_json = "--json" in resto
    pedido = ""
    try:
        if ato in _ATOS_LEGADOS_ESCRITA:
            args, pedido = _extrair_pedido_legado(args, ato, e_uuid7)
        elif "--pedido" in args:
            raise _UsoLegado("`--pedido` só vale em escrita", codigo="uso-invalido", onde="flag", recebido="--pedido", proximo=f"casa {ato} --help")
        cliente = Cliente.do_ambiente(env)
        return _invocar_legado(ato, cliente, args, pedido=pedido, como_json=como_json)
    except _UsoLegado as erro:
        if erro.onde == "flag":
            _garantir_lib_no_path()
            from ajuda.servir import construir_recusa_flag

            return Saida(_SAIDA_USO, "", _recusa_ajuda_json(construir_recusa_flag("casa", ato, str(erro.recebido))))
        return sd.erro_de_uso(erro.codigo, erro.onde, erro.recebido, erro.regra, str(erro), erro.proximo, como_json=como_json)
    except AmbienteIncompleto as erro:
        return sd.ambiente_incompleto(str(erro))
    except SemConexao as erro:
        return sd.sem_conexao(env.get("OLARIA_URL", ""), str(erro))
    except (SemResposta, PrazoAcabou) as erro:
        prazo_s = Cliente.do_ambiente(env).prazo_s
        if ato in _ATOS_LEGADOS_ESCRITA:
            return sd.desfecho_indeterminavel(ato, prazo_s, pedido, como_json=como_json)
        detalhe = f"prazo de {prazo_s:g} s acabou" if isinstance(erro, PrazoAcabou) else str(erro)
        return sd.sem_resposta(detalhe)


def executar(argv: list[str], env: dict[str, str] | None = None, *, prog: str | None = None) -> Saida:
    """Executa uma chamada do verbo `casa` e devolve `Saida` sem escrever nos fluxos."""
    del prog
    do_processo = env is None
    env_map = dict(os.environ if env is None else env)
    if _pede_ajuda(argv):
        return _despachar_ajuda(argv)
    ato, resto = argv[0], list(argv[1:])
    if ato == "verificar":
        return _verificar_casa(resto)
    if ato in _ATOS_ESCRITOR:
        return _despachar_escritor(ato, resto, env_map)
    if ato in _ATOS_LEGADOS:
        return _despachar_legado(ato, resto, env_map, do_processo=do_processo)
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
