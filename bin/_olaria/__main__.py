"""Despacho do verbo `casa` (cards #4214, #4254 e #4766; documento do verbo, referencias/instancias/verbo/casa.md).

Formas canônicas em `casa <ato> ...`. Não abre o banco nem importa `olaria`: só chama o serviço por HTTP.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from . import ajuda as ajuda_
from . import saida as sd
from .cliente import AmbienteIncompleto, Cliente, PrazoAcabou, SemConexao, SemResposta, e_uuid7, novo_id
from .saida import Saida

PEDIDOS_DE_AJUDA = ("--help", "-h", "--ajuda")
VARIANTES_VERBO = {"olaria", "gerador"}
VARIANTES_DESTRUICAO = {"delete", "remover", "excluir", "drop", "destroy", "purge", "rm"}
VARIANTES_CLASSE_CATALOGO = {
    "ligacao": "tipo-de-ligacao",
    "ligacoes": "tipo-de-ligacao",
    "tipos-de-ligacao": "tipo-de-ligacao",
    "tipos_de_ligacao": "tipo-de-ligacao",
    "dicionarios": "dicionario",
    "axiomas": "axioma",
    "tipos-de-evento": "tipo-de-evento",
    "tipos_de_evento": "tipo-de-evento",
    "classes": "shape",
    "shapes": "shape",
}
FLAGS_DE_ENSAIO = ("--dry-run", "--ensaio")
ATOS_LEITURA = {"ler", "listar", "ensaiar", "gerar", "preparar"}
ATOS_LEITURA_CATALOGO = {"ler", "listar", "preparar"}
ATOS_ESCRITA = {"criar", "trocar", "recompor", "renomear", "apagar", "transitar", "nomes"}
_PARTE_YAML = re.compile(r"(?m)^\s*(?:#\s*parte\b|parte\s*:\s*true\b)")


CLASSES_CATALOGO = frozenset({"shape", "dicionario", "tipo-de-ligacao", "axioma", "tipo-de-evento"})


def _classe_canonica(classe: str) -> str:
    return VARIANTES_CLASSE_CATALOGO.get(classe, classe)


def _chave_posicional(classe: str, chave: str) -> str:
    """Resolve chave curta em posição para `<classe>:<slug>` nas classes de ficha (DT 1508)."""
    if classe in CLASSES_CATALOGO or ":" in chave:
        return chave
    return f"{classe}:{chave}"


def _normalizar_chave_ficha_yaml(
    texto: str, classe: str, chave_bruta: str, chave_canonica: str
) -> str:
    """Alinha chave curta `<slug>` no YAML com `<classe>:<slug>` resolvida na posição (DT 1747)."""
    if classe in CLASSES_CATALOGO or not chave_bruta or chave_bruta == chave_canonica:
        return texto
    try:
        import yaml  # type: ignore[import-not-found]

        doc = yaml.safe_load(texto)
    except (ImportError, ValueError, OSError):
        return texto
    if not isinstance(doc, dict):
        return texto
    fichas = doc.get("fichas")
    if not isinstance(fichas, list):
        return texto
    classe_topo = (
        _classe_canonica(doc["classe"].strip())
        if isinstance(doc.get("classe"), str) and doc["classe"].strip()
        else None
    )
    alterado = False
    for item in fichas:
        if not isinstance(item, dict) or item.get("chave") != chave_bruta:
            continue
        cls_item = (
            _classe_canonica(item["classe"].strip())
            if isinstance(item.get("classe"), str) and item["classe"].strip()
            else classe_topo
        )
        if cls_item is None or cls_item == classe:
            item["chave"] = chave_canonica
            alterado = True
    if not alterado:
        return texto
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)


class Uso(Exception):
    """Erro de forma/uso da chamada: devolve saída 2 e o próximo comando em 6 campos."""

    def __init__(self, mensagem: str, *, codigo: str = "uso-invalido", onde: str = "chamada",
                 recebido: object = "", regra: str | None = None, proximo: str = "casa --help"):
        super().__init__(mensagem)
        self.codigo = codigo
        self.onde = onde
        self.recebido = recebido
        self.regra = regra or "A chamada segue a gramática e a forma posicional de `casa`."
        self.proximo = proximo


def _separar_json(args: list) -> tuple[list, bool]:
    return [a for a in args if a != "--json"], "--json" in args


def _extrair_pedido(args: list, ato: str) -> tuple[list, str]:
    if "--fornada" in args:
        idx = args.index("--fornada")
        tem_val = idx + 1 < len(args) and not _e_entrada_yaml(args[idx + 1]) and not args[idx + 1].startswith("--")
        if tem_val:
            val = args[idx + 1]
            limpos = args[:idx] + args[idx + 2:]
            partes = ["casa", ato, *limpos, "--pedido", val]
        else:
            limpos = args[:idx] + args[idx + 1:]
            partes = ["casa", ato, *limpos]
        sugestao = " ".join(p for p in partes if p)
        raise Uso(
            "`--fornada` é variante de flag em escrita; use `--pedido`.",
            codigo="variante-de-flag",
            onde="flag",
            recebido="--fornada",
            regra="Na escrita, o identificador de repetição vem na flag `--pedido <uuid7>`.",
            proximo=sugestao,
        )
    out, pedido = [], ""
    i = 0
    while i < len(args):
        if args[i] == "--pedido":
            if i + 1 >= len(args) or not e_uuid7(args[i + 1]):
                raise Uso(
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


def _arquivo(caminho: str, proximo: str = "casa --help") -> str:
    try:
        return Path(caminho).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as erro:
        raise Uso(
            f"não consegui ler {caminho}: {erro}",
            codigo="arquivo-ilegivel",
            onde="arquivo",
            recebido=caminho,
            regra="O caminho do arquivo YAML precisa existir e ser legível em UTF-8.",
            proximo=proximo,
        ) from erro


def _ler_entrada_yaml(caminho: str | None, *, proximo: str) -> tuple[str, str]:
    if caminho is not None and caminho != "-":
        return caminho, _arquivo(caminho, proximo=proximo)
    if caminho == "-" or not sys.stdin.isatty():
        texto = sys.stdin.read()
        if texto.strip():
            return "<stdin>", texto
    raise Uso(
        "falta o arquivo `.yaml` (ou YAML pela entrada padrão).",
        codigo="yaml-ausente",
        onde="entrada",
        recebido="(vazio)",
        regra="O conteúdo YAML entra por caminho `.yaml` ou pela entrada padrão.",
        proximo=proximo,
    )


def _recusar_parte(texto: str, proximo: str) -> None:
    if _PARTE_YAML.search(texto):
        raise Uso(
            "recorte marcado como `parte` é recusado antes da escrita.",
            codigo="recorte-parcial",
            onde="yaml",
            recebido="parte",
            regra="Conteúdo YAML marcado como `parte` é recusado com saída 2 antes do envio ao escritor.",
            proximo=proximo,
        )


def _e_yaml(argumento: str) -> bool:
    return argumento.endswith((".yaml", ".yml"))


def _e_entrada_yaml(argumento: str) -> bool:
    return argumento == "-" or _e_yaml(argumento)


def _ler(cliente: Cliente, args: list, *, como_json: bool = False, aviso_variante: str = "") -> Saida:
    if not args or args[0].startswith("--"):
        raise Uso("ler exige a classe como primeiro argumento", onde="classe", recebido=args[0] if args else "",
                  proximo="busca listar")
    classe, resto = _classe_canonica(args[0]), args[1:]
    fichas = "--fichas" in resto
    chaves = [a for a in resto if a != "--fichas"]
    if any(c.startswith("--") for c in chaves):
        ruins = next(c for c in chaves if c.startswith("--"))
        raise Uso(f"opção desconhecida: {ruins}", onde="flag", recebido=ruins, proximo="busca ler --help")
    if fichas and chaves:
        raise Uso("use `--fichas` sem chaves, ou passe as chaves para ler", onde="args", recebido=" ".join(resto),
                  proximo=f"busca ler shape:{classe} --fichas")
    r = cliente.ler(classe, chaves, fichas)
    return sd.traduzir("ler", r.status, r.corpo, como_json=como_json, aviso_variante=aviso_variante)


def _preparar(cliente: Cliente, args: list, *, como_json: bool = False, aviso_variante: str = "") -> Saida:
    if not args or args[0].startswith("--"):
        raise Uso("preparar exige a classe como primeiro argumento", onde="classe", recebido="", proximo="busca listar")
    classe = _classe_canonica(args[0])
    nota = aviso_variante or f"aviso: forma canônica busca ler shape:{classe}"
    return _ler(cliente, [classe, *args[1:]], como_json=como_json, aviso_variante=nota)


def _listar(cliente: Cliente, args: list, *, como_json: bool = False, aviso_variante: str = "") -> Saida:
    flags_validas = ("--filhas", "--aponta-para", "--capacidade")
    for a in args:
        if a.startswith("--") and a not in flags_validas:
            raise Uso(f"opção desconhecida: {a}", onde="flag", recebido=a, proximo="busca listar")
    usadas = [f for f in flags_validas if f in args]
    if len(usadas) > 1:
        raise Uso(
            "use `--filhas <slug>`, `--aponta-para <slug>` ou `--capacidade <slug>`, não mais de uma na mesma chamada",
            onde="flag",
            recebido=" ".join(args),
            proximo="busca listar shape --filhas <slug>",
        )
    if usadas:
        flag = usadas[0]
        idx = args.index(flag)
        if idx + 1 >= len(args) or args[idx + 1].startswith("--") or not args[idx + 1].strip():
            raise Uso(
                f"`{flag}` exige o slug",
                onde=flag,
                recebido=" ".join(args),
                proximo=f"busca listar shape {flag} <slug>",
            )
        alvo = args[idx + 1]
        resto = [_classe_canonica(r) for r in (args[:idx] + args[idx + 2:])]
        if len(resto) != 1 or resto[0] != "shape":
            raise Uso(
                f"`{flag}` só vale em `busca listar shape`",
                onde="classe",
                recebido=" ".join(args),
                proximo=f"busca listar shape {flag} {alvo}",
            )
        r = cliente.listar(
            "shape",
            filhas=alvo if flag == "--filhas" else None,
            aponta_para=alvo if flag == "--aponta-para" else None,
            capacidade=alvo if flag == "--capacidade" else None,
        )
        return sd.traduzir("listar", r.status, r.corpo, como_json=como_json, aviso_variante=aviso_variante)
    if len(args) > 1:
        raise Uso("listar aceita no máximo a classe", onde="args", recebido=" ".join(args), proximo="busca listar")
    classe = _classe_canonica(args[0]) if args else ""
    r = cliente.listar(classe)
    return sd.traduzir("listar", r.status, r.corpo, como_json=como_json, aviso_variante=aviso_variante)


def _mensagem_versao_invalida(valor: str) -> str:
    return (
        f"`{valor}` não é um uuid v7 de versão lida da ficha "
        "(em ficha com documento no git, use `versao_ficha` de `busca ler <chave>` "
        "ou `ficha.versao` de `busca consultar <chave> --json`, não o sha do documento)."
    )


def _validar_uuid_ensaiar(valor: str, *, regra: str, proximo: str) -> str:
    if not e_uuid7(valor):
        raise Uso(
            _mensagem_versao_invalida(valor),
            codigo="versao-invalida",
            onde="versao",
            recebido=valor,
            regra=regra,
            proximo=proximo,
        )
    return valor


def _extrair_versao_ensaiar(ato_alvo: str | None, pos: list[str], *, verbo: str) -> str | None:
    """Valida a versão posicional em `ensaiar trocar|recompor` com a mesma régua da gravação (DT #1387)."""
    if not pos or ato_alvo not in ("trocar", "recompor"):
        return None
    if ato_alvo == "trocar":
        regra = (
            "Chamada a `trocar` sem `<versao>` em posição (salvo lote em `<arquivo.yaml>` com `versao` por item), "
            "ou com `<versao>` que não é uuid v7, para antes da Olaria."
        )
        if len(pos) == 1:
            return _validar_uuid_ensaiar(pos[0], regra=regra, proximo=f"{verbo} ensaiar trocar <classe> <chave> <versao> <arquivo.yaml>")
        if len(pos) == _POS_TROCAR_COMPLETO:
            cls_e = _classe_canonica(pos[0])
            chv_e = _chave_posicional(cls_e, pos[1])
            return _validar_uuid_ensaiar(pos[2], regra=regra, proximo=_proximo_leitura_versao(verbo, cls_e, chv_e))
        cls_sug = _classe_canonica(pos[0])
        chv_sug = pos[1] if len(pos) >= _POS_CLASSE_CHAVE else "<chave>"
        raise Uso(
            "ensaiar trocar exige `<classe> <chave> <versao> [<arquivo.yaml>]` em posição, ou `<arquivo.yaml>` com `versao` em cada item.",
            codigo="versao-ausente",
            onde="versao",
            recebido=" ".join(pos),
            regra=regra,
            proximo=_proximo_leitura_versao(verbo, cls_sug, chv_sug),
        )
    regra_rec = "Chamada a `recompor` exige `<classe> <versao>` com uuid v7 válido."
    if len(pos) == 1:
        return _validar_uuid_ensaiar(pos[0], regra=regra_rec, proximo=f"{verbo} ler <classe> --fichas")
    if len(pos) == _POS_CLASSE_CHAVE:
        cls_e = _classe_canonica(pos[0])
        return _validar_uuid_ensaiar(pos[1], regra=regra_rec, proximo=f"{verbo} ler {cls_e} --fichas")
    cls_sug = _classe_canonica(pos[0])
    raise Uso(
        "ensaiar recompor exige `<classe> <versao> [<arquivo.yaml>]` em posição.",
        codigo="versao-ausente",
        onde="versao",
        recebido=" ".join(pos),
        regra=regra_rec,
        proximo=f"{verbo} ler {cls_sug} --fichas",
    )


def _ensaiar(cliente: Cliente, args: list, *, como_json: bool = False, aviso_variante: str = "") -> Saida:
    if any(a.startswith("--") for a in args):
        flag = next(a for a in args if a.startswith("--"))
        raise Uso(f"ensaiar: opção desconhecida {flag}", onde="flag", recebido=flag,
                  proximo="casa ensaiar <arquivo.yaml>")
    if not args:
        raise Uso("ensaiar quer `[<criar|trocar|recompor>] ... <arquivo.yaml>`",
                  onde="args", recebido="", proximo="casa ensaiar <arquivo.yaml>")
    ato_alvo: str | None = None
    versao: str | None = None
    resto = list(args)
    if resto[0] in ("criar", "trocar", "recompor"):
        ato_alvo = resto.pop(0)
        if not resto:
            raise Uso(f"ensaiar {ato_alvo} quer os argumentos de {ato_alvo} ou `<arquivo.yaml>`",
                      onde="args", recebido=ato_alvo, proximo=f"casa ensaiar {ato_alvo} <arquivo.yaml>")
    arquivos = [a for a in resto if _e_entrada_yaml(a)]
    if ato_alvo is None and not arquivos:
        alvo = resto[0] if resto else ""
        proximo = f"casa verificar {alvo}".strip() if alvo else "casa verificar"
        raise Uso(
            "Use `casa verificar` para conferir capacidade, estrato ou classe já gravada; `casa ensaiar` pede um arquivo `.yaml`.",
            codigo="uso-invalido",
            onde="args",
            recebido=" ".join(resto),
            regra="O ato `ensaiar` do verbo `casa` confere uma mudança em YAML; o gravado se confere com `casa verificar`.",
            proximo=proximo,
        )
    if len(arquivos) > 1:
        raise Uso("passe apenas um arquivo `.yaml` em ensaiar", onde="args", recebido=" ".join(resto),
                  proximo="casa ensaiar <arquivo.yaml>")
    pos_sem_arq = [a for a in resto if not _e_entrada_yaml(a)]
    versao = _extrair_versao_ensaiar(ato_alvo, pos_sem_arq, verbo="casa")
    caminho = arquivos[0] if arquivos else None
    _, texto = _ler_entrada_yaml(caminho, proximo=f"casa ensaiar {ato_alvo or 'criar'} <arquivo.yaml>")
    _recusar_parte(texto, "busca ler shape:<classe> --fichas")
    if ato_alvo == "trocar" and len(pos_sem_arq) >= _POS_CLASSE_CHAVE:
        cls_e = _classe_canonica(pos_sem_arq[0])
        texto = _normalizar_chave_ficha_yaml(texto, cls_e, pos_sem_arq[1], _chave_posicional(cls_e, pos_sem_arq[1]))
    # ensaiar sem ato ensaia criar, para acusar ficha-chave-ja-existe como criar acusa.
    r = cliente.ensaiar(texto, ato=ato_alvo or "criar", versao=versao)
    return sd.traduzir("ensaiar", r.status, r.corpo, como_json=como_json, aviso_variante=aviso_variante)


def _criar(cliente: Cliente, args: list, *, pedido: str = "", como_json: bool = False) -> Saida:
    if any(a.startswith("--") for a in args):
        flag = next(a for a in args if a.startswith("--"))
        raise Uso(f"criar: opção desconhecida {flag}", onde="flag", recebido=flag,
                  proximo="casa criar <arquivo.yaml>")
    if len(args) > 2:
        raise Uso("criar aceita `[<classe>] [<arquivo.yaml>]`", onde="args", recebido=" ".join(args),
                  proximo="casa criar <arquivo.yaml>")
    caminho: str | None = None
    if len(args) == 1:
        if _e_entrada_yaml(args[0]):
            caminho = args[0]
    elif len(args) == 2:
        if not _e_entrada_yaml(args[1]):
            raise Uso("o segundo argumento posicional de criar precisa ser `.yaml`", onde="arquivo", recebido=args[1],
                      proximo=f"casa criar {_classe_canonica(args[0])} <arquivo.yaml>")
        caminho = args[1]
    _, texto = _ler_entrada_yaml(caminho, proximo="casa criar <arquivo.yaml>")
    _recusar_parte(texto, "busca ler shape:<classe> --fichas")
    if not cliente.sujeito:
        return sd.ambiente_incompleto("PF_SUJEITO")
    pedido_id = pedido or novo_id()
    try:
        r = cliente.criar(texto, pedido_id)
    except PrazoAcabou:
        return sd.desfecho_indeterminavel("criar", cliente.prazo_s, pedido_id, como_json=como_json)
    return sd.traduzir("criar", r.status, r.corpo, como_json=como_json, fornada=pedido_id)


def _trocar(cliente: Cliente, args: list, *, pedido: str = "", como_json: bool = False) -> Saida:
    if any(a.startswith("--") for a in args):
        flag = next(a for a in args if a.startswith("--"))
        raise Uso(f"trocar: opção desconhecida {flag}", onde="flag", recebido=flag,
                  proximo="casa trocar <classe> <chave> <versao> <arquivo.yaml>")
    if len(args) == 1 and _e_entrada_yaml(args[0]):
        classe, chave, versao, caminho = None, None, None, args[0]
        _, texto = _ler_entrada_yaml(caminho, proximo="casa trocar <arquivo.yaml>")
    else:
        if len(args) < 3 or len(args) > 4:
            classe_sug = _classe_canonica(args[0]) if args and not _e_entrada_yaml(args[0]) else "<classe>"
            chave_sug = args[1] if len(args) >= 2 and not _e_entrada_yaml(args[1]) else "<chave>"
            raise Uso(
                "trocar exige `<classe> <chave> <versao> [<arquivo.yaml>]` em posição, ou `<arquivo.yaml>` com `versao` em cada item.",
                codigo="versao-ausente",
                onde="versao",
                recebido=" ".join(args) or "(vazio)",
                regra="Chamada a `trocar` sem `<versao>` em posição (salvo lote em `<arquivo.yaml>` com `versao` por item), ou com `<versao>` que não é uuid v7, para antes da Olaria.",
                proximo=_proximo_leitura_versao("casa", classe_sug, chave_sug),
            )
        classe = _classe_canonica(args[0])
        chave = _chave_posicional(classe, args[1])
        versao = args[2]
        if not e_uuid7(versao):
            raise Uso(
                _mensagem_versao_invalida(versao),
                codigo="versao-invalida",
                onde="versao",
                recebido=versao,
                regra="Chamada a `trocar` sem `<versao>` em posição, ou com `<versao>` que não é uuid v7, para antes da Olaria.",
                proximo=_proximo_leitura_versao("casa", classe, chave),
            )
        caminho = args[3] if len(args) == 4 else None
        if caminho is not None and not _e_entrada_yaml(caminho):
            raise Uso("o caminho da mudança em trocar precisa ser `.yaml`", onde="arquivo", recebido=caminho,
                      proximo=f"casa trocar {classe} {chave} {versao} <arquivo.yaml>")
        _, texto = _ler_entrada_yaml(caminho, proximo=f"casa trocar {classe} {chave} {versao} <arquivo.yaml>")
        _recusar_parte(texto, _proximo_leitura_versao("casa", classe, chave))
        texto = _normalizar_chave_ficha_yaml(texto, classe, args[1], chave)
    if not cliente.sujeito:
        return sd.ambiente_incompleto("PF_SUJEITO")
    pedido_id = pedido or novo_id()
    try:
        r = cliente.trocar(texto, versao, pedido_id, classe=classe, chave=chave)
    except PrazoAcabou:
        return sd.desfecho_indeterminavel("trocar", cliente.prazo_s, pedido_id, como_json=como_json)
    return sd.traduzir("trocar", r.status, r.corpo, como_json=como_json, fornada=pedido_id)


def _recompor(cliente: Cliente, args: list, *, pedido: str = "", como_json: bool = False) -> Saida:
    if any(a.startswith("--") for a in args):
        flag = next(a for a in args if a.startswith("--"))
        raise Uso(f"recompor: opção desconhecida {flag}", onde="flag", recebido=flag,
                  proximo="casa recompor <classe> <versao> <arquivo.yaml>")
    if len(args) < 2 or len(args) > 3:
        classe_sug = _classe_canonica(args[0]) if args and not _e_entrada_yaml(args[0]) else "<classe>"
        raise Uso(
            "recompor exige `<classe> <versao> [<arquivo.yaml>]` em posição.",
            codigo="versao-ausente",
            onde="versao",
            recebido=" ".join(args) or "(vazio)",
            regra="Chamada a `recompor` sem `<versao>` em posição, ou com `<versao>` que não é uuid v7, para antes da Olaria.",
            proximo=f"busca ler shape:{classe_sug} --fichas",
        )
    classe, versao = _classe_canonica(args[0]), args[1]
    if not e_uuid7(versao):
        raise Uso(
            f"`{versao}` não é um uuid v7 de versão lida.",
            codigo="versao-invalida",
            onde="versao",
            recebido=versao,
            regra="Chamada a `recompor` sem `<versao>` em posição, ou com `<versao>` que não é uuid v7, para antes da Olaria.",
            proximo=f"busca ler shape:{classe} --fichas",
        )
    caminho = args[2] if len(args) == 3 else None
    if caminho is not None and not _e_entrada_yaml(caminho):
        raise Uso("o caminho da mudança em recompor precisa ser `.yaml`", onde="arquivo", recebido=caminho,
                  proximo=f"casa recompor {classe} {versao} <arquivo.yaml>")
    _, texto = _ler_entrada_yaml(caminho, proximo=f"casa recompor {classe} {versao} <arquivo.yaml>")
    _recusar_parte(texto, f"busca ler shape:{classe} --fichas")
    if not cliente.sujeito:
        return sd.ambiente_incompleto("PF_SUJEITO")
    pedido_id = pedido or novo_id()
    try:
        r = cliente.recompor(texto, versao, pedido_id)
    except PrazoAcabou:
        return sd.desfecho_indeterminavel("recompor", cliente.prazo_s, pedido_id, como_json=como_json)
    return sd.traduzir("recompor", r.status, r.corpo, como_json=como_json, fornada=pedido_id)


def _renomear(cliente: Cliente, args: list, *, pedido: str = "", como_json: bool = False) -> Saida:
    classe, pos = None, []
    i = 0
    while i < len(args):
        if args[i] == "--classe":
            if i + 1 >= len(args) or not args[i + 1].strip():
                raise Uso("--classe quer o slug da classe", onde="classe", recebido="",
                          proximo="casa renomear <classe> <chave> <nova_chave>")
            classe = args[i + 1]
            i += 2
        elif args[i].startswith("--"):
            raise Uso(f"renomear: opção desconhecida {args[i]}", onde="flag", recebido=args[i],
                      proximo="casa renomear <classe> <chave> <nova_chave>")
        else:
            pos.append(args[i])
            i += 1
    if len(pos) == 3 and classe is None:
        classe, chave, nova_chave = pos[0], pos[1], pos[2]
    elif len(pos) == 2 and classe:
        chave, nova_chave = pos[0], pos[1]
    else:
        raise Uso("renomear exige `<classe> <chave> <nova_chave>`", onde="args", recebido=" ".join(args),
                  proximo="casa renomear <classe> <chave> <nova_chave>")
    if not all(x.strip() for x in (classe, chave, nova_chave)):
        raise Uso("classe, chave e nova_chave não podem ser vazias", onde="args", recebido=" ".join(args),
                  proximo="casa renomear <classe> <chave> <nova_chave>")
    classe = _classe_canonica(classe)
    if not cliente.sujeito:
        return sd.ambiente_incompleto("PF_SUJEITO")
    pedido_id = pedido or novo_id()
    try:
        r = cliente.renomear(chave, nova_chave, pedido_id, origem="casa renomear", classe=classe)
    except PrazoAcabou:
        return sd.desfecho_indeterminavel("renomear", cliente.prazo_s, pedido_id, como_json=como_json)
    return sd.traduzir("renomear", r.status, r.corpo, como_json=como_json, fornada=pedido_id)


def _apagar(cliente: Cliente, args: list, *, pedido: str = "", como_json: bool = False) -> Saida:
    forma = "casa apagar <classe> <chave> <motivo> [--com <classe> <chave>]..."
    # O motivo vai até o primeiro `--com`; cada `--com` leva a classe e a chave de mais uma ficha do mesmo descarte.
    corte = args.index("--com") if "--com" in args else len(args)
    cabeca, resto = args[:corte], args[corte:]
    outra = next((a for a in cabeca if a.startswith("--")), None) or next(
        (a for a in resto if a.startswith("--") and a != "--com"), None)
    if outra:
        raise Uso(f"apagar: opção desconhecida {outra}", onde="flag", recebido=outra, proximo=forma)
    if len(cabeca) < 3 or not cabeca[0].strip() or not cabeca[1].strip() or not " ".join(cabeca[2:]).strip():
        raise Uso("apagar exige `<classe> <chave> <motivo>`, com o motivo antes de qualquer `--com`", onde="args",
                  recebido=" ".join(args), proximo=forma)
    com: list = []
    i = 0
    while i < len(resto):
        grupo = resto[i + 1:i + 3]
        if resto[i] != "--com" or len(grupo) < 2 or any(not x.strip() or x.startswith("--") for x in grupo):
            raise Uso("`--com` leva `<classe> <chave>`", onde="--com", recebido=" ".join(resto[i:i + 3]), proximo=forma)
        com.append((_classe_canonica(grupo[0]), grupo[1]))
        i += 3
    if not cliente.sujeito:
        return sd.ambiente_incompleto("PF_SUJEITO")
    classe, chave, motivo = _classe_canonica(cabeca[0]), cabeca[1], " ".join(cabeca[2:]).strip()
    pedido_id = pedido or novo_id()
    try:
        r = cliente.apagar(chave, motivo, pedido_id, origem="casa apagar", classe=classe, com=com)
    except PrazoAcabou:
        return sd.desfecho_indeterminavel("apagar", cliente.prazo_s, pedido_id, como_json=como_json)
    return sd.traduzir("apagar", r.status, r.corpo, como_json=como_json, fornada=pedido_id)


def _transitar(cliente: Cliente, args: list, *, pedido: str = "", como_json: bool = False) -> Saida:
    forma = "casa transitar <classe> <chave> <estado>"
    outra = next((a for a in args if a.startswith("--")), None)
    if outra:
        raise Uso(f"transitar: opção desconhecida {outra}", onde="flag", recebido=outra, proximo=forma)
    if len(args) != 3 or not all(a.strip() for a in args):
        raise Uso("transitar exige `<classe> <chave> <estado>`", onde="args", recebido=" ".join(args), proximo=forma)
    classe, chave, para = _classe_canonica(args[0]), args[1], args[2]
    if not cliente.sujeito:
        return sd.ambiente_incompleto("PF_SUJEITO")
    pedido_id = pedido or novo_id()
    try:
        r = cliente.transitar(classe, chave, para, pedido_id, origem="casa transitar")
    except PrazoAcabou:
        return sd.desfecho_indeterminavel("transitar", cliente.prazo_s, pedido_id, como_json=como_json)
    return sd.traduzir("transitar", r.status, r.corpo, como_json=como_json, fornada=pedido_id)


def _gerar(cliente: Cliente, args: list, *, como_json: bool = False, aviso_variante: str = "") -> Saida:
    if args:
        raise Uso("gerar não recebe argumento", onde="args", recebido=" ".join(args), proximo="casa gerar")
    r = cliente.gerar()
    return sd.traduzir("gerar", r.status, r.corpo, como_json=como_json, aviso_variante=aviso_variante)


def _proximo_para_gravar(args: list, env: dict) -> str:
    limpos = [a for a in args if not a.startswith("--") and a != "--json"]
    if len(limpos) >= 2 and not _e_entrada_yaml(limpos[0]) and not _e_entrada_yaml(limpos[1]):
        classe, chave = _classe_canonica(limpos[0]), limpos[1]
        try:
            r = Cliente.do_ambiente(env).ler(classe, [chave])
            if r.status == 200 and r.corpo.get("versao"):
                return f"casa trocar {classe} {chave} {r.corpo['versao']}"
        except Exception:
            pass
        return f"casa trocar {classe} {chave} <versao>  |  casa criar {classe} <arquivo.yaml>"
    arq = next((a for a in limpos if _e_entrada_yaml(a)), "<arquivo.yaml>")
    return f"casa criar {arq}  |  casa trocar <classe> <chave> <versao> {arq}"


RECORTES_LISTAR = ("--filhas", "--aponta-para", "--capacidade")
PROGS_SEM_LEITURA = {"casa", "ontologia", "olaria"}


def _proximo_busca_para_leitura(ato: str, args: list) -> str:
    """Monta o comando em `busca` para quem tentou ler ou listar por `casa` ou `casa` (#4488).

    Leva o recorte de `listar shape` (`--filhas`, `--aponta-para`, `--capacidade`, com o slug) e
    troca `ler <classe> --fichas` por `busca ler shape:<classe> --fichas`, o conjunto que o recompor aceita.
    """
    limpos: list[str] = []
    recorte: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in RECORTES_LISTAR:
            recorte.append(a)
            if i + 1 < len(args) and not args[i + 1].startswith("--"):
                recorte.append(args[i + 1])
                i += 1
        elif not a.startswith("--"):
            limpos.append(a)
        i += 1
    if ato == "listar":
        base = f"busca listar {_classe_canonica(limpos[0])}" if limpos else "busca listar"
        return " ".join([base, *recorte])
    if "--fichas" in args and limpos:
        return f"busca ler shape:{_classe_canonica(limpos[0])} --fichas"
    if len(limpos) >= 2:
        chave = limpos[1] if ":" in limpos[1] else f"{_classe_canonica(limpos[0])}:{limpos[1]}"
        return f"busca ler {chave}"
    if len(limpos) == 1:
        if ":" in limpos[0]:
            return f"busca ler {limpos[0]}"
        return f"busca listar {_classe_canonica(limpos[0])}"
    return "busca ler <chave>"


def _proximo_para_destruicao(args: list) -> str:
    """O verbo não tem `retirar`: a palavra de destruição leva à leitura do objeto, nunca a `apagar`."""
    limpos = [a for a in args if not a.startswith("--") and not _e_entrada_yaml(a)
              and a.lower() not in VARIANTES_DESTRUICAO]
    return _proximo_busca_para_leitura("ler" if len(limpos) >= 2 else "listar", limpos)


def _checar_gates_de_uso(ato: str, args: list, *, prog: str, como_json: bool, env: dict) -> Saida | None:
    if prog in PROGS_SEM_LEITURA and ato in ATOS_LEITURA_CATALOGO:
        return sd.erro_de_uso(
            "ato-recusado", "ato", ato,
            f"O verbo `{prog}` não expõe leitura nem listagem; toda leitura, consulta e listagem mora em `busca` (#4488).",
            "Use `busca` para ler, consultar ou listar fichas e catálogo.",
            _proximo_busca_para_leitura(ato, args),
            como_json=como_json,
        )
    if any(t.lower() in VARIANTES_DESTRUICAO for t in [ato, *args]):
        ruim = next(t for t in [ato, *args] if t.lower() in VARIANTES_DESTRUICAO)
        return sd.erro_de_uso(
            "termo-de-destruicao", "ato", ruim,
            "Palavra de destruição não executa e leva à leitura do objeto, nunca a `apagar` ou `retirar`.",
            "Leia o objeto antes de decidir; tirar a ficha de vez é `apagar` e remover documento órfão é `retirar`.",
            _proximo_para_destruicao(args),
            como_json=como_json,
        )
    if any(f in FLAGS_DE_ENSAIO for f in args):
        flag = next(f for f in args if f in FLAGS_DE_ENSAIO)
        sem_flag = [a for a in args if a not in FLAGS_DE_ENSAIO]
        ato_alvo = ato if ato in ("criar", "trocar", "recompor") else ""
        sug = " ".join(x for x in ["casa", "ensaiar", ato_alvo, *sem_flag] if x)
        return sd.erro_de_uso(
            "variante-de-flag", "flag", flag,
            "As flags `--dry-run` e `--ensaio` não executam escrita: o ensaio usa o ato `ensaiar`.",
            "Use `casa ensaiar` em vez de flag de simulação.",
            sug,
            como_json=como_json,
        )
    if ato == "sonda":
        alvo = args[0] if args and not args[0].startswith("--") else ""
        proximo = f"casa verificar {alvo}".strip() if alvo else "casa verificar"
        return sd.erro_de_uso(
            "uso-invalido", "ato", "sonda",
            "A conferência do que já está gravado saiu de `casa` e mora em `casa verificar`.",
            "Use `casa verificar <estrato:slug|capacidade:slug|classe>` para conferir o gravado.",
            proximo,
            como_json=como_json,
        )
    if ato == "gravar" and prog != "casa":
        proximo = _proximo_para_gravar(args, env)
        return sd.erro_de_uso(
            "ato-recusado", "ato", "gravar",
            "Toda classe da ontologia opera como classe guardada: `gravar` é recusado e substituído por `criar` ou `trocar`.",
            "Use `casa criar` para objeto novo ou `casa trocar <classe> <chave> <versao>` para objeto existente.",
            proximo,
            como_json=como_json,
        )
    if prog in VARIANTES_VERBO and ato in ATOS_ESCRITA:
        return sd.erro_de_uso(
            "variante-em-escrita", "verbo", f"{prog} {ato}",
            "Variante de verbo (`olaria`, `gerador`) só executa em leitura; na escrita recusa sem tocar no banco.",
            f"Chame a forma canônica `casa {ato}`.",
            f"casa {ato} {' '.join(args)}".strip(),
            como_json=como_json,
        )
    return None


def _ler_lote_nomes(caminho: str, sub: str) -> list[dict]:
    import json
    proximo = f"casa nomes {sub} --help"
    if caminho == "-":
        texto = sys.stdin.read()
    else:
        texto = _arquivo(caminho, proximo=proximo)
    if not texto.strip():
        raise Uso("entrada de nomes vazia", codigo="uso-invalido", onde="entrada", recebido="(vazio)", proximo=proximo)
    dados = None
    try:
        dados = json.loads(texto)
    except ValueError:
        try:
            import yaml  # type: ignore[import-not-found]
            dados = yaml.safe_load(texto)
        except (ImportError, ValueError, OSError) as erro:
            raise Uso(f"não consegui ler o lote de nomes: {erro}", codigo="uso-invalido", onde="entrada",
                      recebido=caminho, proximo=proximo) from erro
    if isinstance(dados, dict) and isinstance(dados.get("nomes"), list):
        dados = dados["nomes"]
    if not isinstance(dados, list) or not dados or not all(isinstance(x, dict) for x in dados):
        raise Uso("o lote de nomes deve ser uma lista não vazia de objetos", codigo="uso-invalido",
                  onde="entrada", recebido=caminho, proximo=proximo)
    return dados


def _carregar_camada_escrita():
    raiz_lib = Path(__file__).resolve().parents[2] / "lib"
    if str(raiz_lib) not in sys.path:
        sys.path.insert(0, str(raiz_lib))
    try:
        from cliente_io.escritor import OpcoesExecucao, executar_ato_escrever, verbo_esta_ligado
        from cliente_io.escritor_borda import carregar_politica, ler_token_descritor
        from cliente_io.escritor_tipos import ContextoEscrita, RecusaEscrita
    except ImportError:
        return None
    return (
        OpcoesExecucao,
        executar_ato_escrever,
        verbo_esta_ligado,
        ler_token_descritor,
        carregar_politica,
        ContextoEscrita,
        RecusaEscrita,
    )


def _extrair_yaml_para_escritor(
    args: list[str], ato: str, *, verbo: str = "casa"
) -> tuple[list[str], str, bytes]:
    restantes: list[str] = []
    caminho_yaml: str | None = None
    for item in args:
        if caminho_yaml is None and _e_entrada_yaml(item):
            caminho_yaml = item
        else:
            restantes.append(item)
    proximo = f"{verbo} {ato} <arquivo.yaml>"
    if caminho_yaml is not None and caminho_yaml != "-":
        _, texto = _ler_entrada_yaml(caminho_yaml, proximo=proximo)
        return restantes, texto, texto.encode("utf-8")
    _, texto = _ler_entrada_yaml(caminho_yaml, proximo=proximo)
    return restantes, texto, texto.encode("utf-8")


def _prazo_ns_escritor(env: dict[str, str]) -> int:
    import time

    prazo_raw = (env.get("PF_PRAZO_S") or "").strip()
    if not prazo_raw:
        return 0
    try:
        v = float(prazo_raw)
    except ValueError:
        return 0
    return time.monotonic_ns() + int(v * 1_000_000_000) if v > 0 else 0


_VARIANTES_CLASSE_OLARIA_LOTE: dict[str, str] = {
    "classes": "shape",
    "shapes": "shape",
    "dicionarios": "dicionario",
    "ligacao": "tipo-de-ligacao",
    "ligacoes": "tipo-de-ligacao",
    "tipos-de-ligacao": "tipo-de-ligacao",
    "tipos_de_ligacao": "tipo-de-ligacao",
    "axiomas": "axioma",
    "tipos-de-evento": "tipo-de-evento",
    "tipos_de_evento": "tipo-de-evento",
}
_CHAVES_ENVELOPE_OLARIA_LOTE = frozenset(
    {"classe", "classes", "shapes", "dicionarios", "tipos_de_ligacao", "axiomas", "tipos_de_evento", "fichas"}
)
_SECOES_CATALOGO_OLARIA_LOTE: tuple[tuple[str, str], ...] = (
    ("classes", "shape"),
    ("shapes", "shape"),
    ("dicionarios", "dicionario"),
    ("tipos_de_ligacao", "casa"),
    ("axiomas", "casa"),
    ("tipos_de_evento", "casa"),
)


def _extrair_alvo_ficha_lote(item: dict[str, object], classe_padrao: str | None) -> tuple[str, str]:
    chave = str(item.get("chave") or "").strip()
    classe_raw = str(item.get("classe") or "").strip()
    if classe_raw:
        classe = _VARIANTES_CLASSE_OLARIA_LOTE.get(classe_raw, classe_raw)
    elif ":" in chave:
        pfx = chave.split(":", 1)[0]
        classe = _VARIANTES_CLASSE_OLARIA_LOTE.get(pfx, pfx)
    elif classe_padrao:
        limpa = classe_padrao.strip()
        classe = _VARIANTES_CLASSE_OLARIA_LOTE.get(limpa, limpa)
    else:
        classe = "ficha"
    return classe, (chave or f"{classe}:lote")


def _extrair_alvos_yaml_olaria(texto: str, *, classe_padrao: str | None = None) -> list[tuple[str, str]]:
    import yaml  # type: ignore[import-not-found]
    from cliente_io.escritor_tipos import ErroEscrita, RecusaEscrita

    try:
        docs = list(yaml.safe_load_all(texto))
    except yaml.YAMLError as exc:
        raise RecusaEscrita(
            ErroEscrita(
                saida=2,
                codigo="chave-invalida",
                onde="yaml",
                recebido=str(exc),
                regra="o lote enviado ao escritor deve ser YAML válido",
                cura="corrija a sintaxe YAML da entrada e repita a chamada",
                proximo="",
            )
        ) from exc
    alvos: list[tuple[str, str]] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        classe_unica = doc.get("classe")
        classe_doc = classe_unica.strip() if isinstance(classe_unica, str) and classe_unica.strip() else classe_padrao
        fichas = doc.get("fichas")
        if isinstance(fichas, list):
            alvos.extend(
                _extrair_alvo_ficha_lote(item, classe_doc)
                for item in fichas
                if isinstance(item, dict)
            )
        if isinstance(classe_unica, dict):
            slug = str(classe_unica.get("slug") or "").strip()
            alvos.append(("shape", f"shape:{slug}" if slug else "shape:lote"))
        for chave_lista, classe_cat in _SECOES_CATALOGO_OLARIA_LOTE:
            itens = doc.get(chave_lista)
            if isinstance(itens, list):
                for item in itens:
                    if isinstance(item, dict):
                        slug = str(item.get("slug") or item.get("classe") or "").strip()
                        alvos.append((classe_cat, f"{classe_cat}:{slug}" if slug else f"{classe_cat}:lote"))
        tem_envelope = any(k in doc for k in _CHAVES_ENVELOPE_OLARIA_LOTE)
        if not tem_envelope and ("chave" in doc or "classe" in doc):
            alvos.append(_extrair_alvo_ficha_lote(doc, classe_padrao))
    return alvos


def _alvo_primario_de_lote(texto: str, *, classe_padrao: str | None = None) -> tuple[str, str]:
    alvos = _extrair_alvos_yaml_olaria(texto, classe_padrao=classe_padrao)
    for cls, chv in alvos:
        if cls == "segredo" or chv.startswith("segredo:"):
            return cls, chv
    if alvos:
        return alvos[0]
    cls = _classe_canonica(classe_padrao) if classe_padrao else "ficha"
    return cls, f"{cls}:lote"


def _proximo_leitura_versao(verbo: str, classe: str, chave: str) -> str:
    """A releitura da versão é do `busca` para todo verbo de escrita (#4488)."""
    return f"busca ler {chave}" if ":" in chave else f"busca ler {classe}:{chave}"


_POS_CLASSE_CHAVE = 2
_POS_TROCAR_COMPLETO = 3


def _preparar_ensaiar_escritor(
    args: list[str], pos_candidatos: list[str], arquivos: list[str], *, verbo: str
) -> tuple[list[str], bytes]:
    if not args:
        raise Uso(
            "ensaiar quer `[<criar|trocar|recompor>] ... <arquivo.yaml>`",
            onde="args",
            recebido="",
            proximo=f"{verbo} ensaiar <arquivo.yaml>",
        )
    ato_alvo: str | None = None
    resto_pos = list(pos_candidatos)
    if resto_pos and resto_pos[0] in ("criar", "trocar", "recompor"):
        ato_alvo = resto_pos.pop(0)
        if not resto_pos and not arquivos:
            raise Uso(
                f"ensaiar {ato_alvo} quer os argumentos de {ato_alvo} ou `<arquivo.yaml>`",
                onde="args",
                recebido=ato_alvo,
                proximo=f"{verbo} ensaiar {ato_alvo} <arquivo.yaml>",
            )
    if ato_alvo is None and not arquivos:
        alvo = resto_pos[0] if resto_pos else ""
        proximo = f"casa verificar {alvo}".strip() if alvo else "casa verificar"
        raise Uso(
            f"Use `casa verificar` para conferir capacidade, estrato ou classe já gravada; `{verbo} ensaiar` pede um arquivo `.yaml`.",
            codigo="uso-invalido",
            onde="args",
            recebido=" ".join(resto_pos),
            regra="O ato `ensaiar` confere uma mudança em YAML; o gravado se confere com `casa verificar`.",
            proximo=proximo,
        )
    ato_alvo = ato_alvo or "criar"
    versao_validada = _extrair_versao_ensaiar(ato_alvo, resto_pos, verbo=verbo)
    _, texto, stdin_bytes = _extrair_yaml_para_escritor(args, "ensaiar", verbo=verbo)
    _recusar_parte(texto, f"{verbo} ensaiar {ato_alvo} <arquivo.yaml>")
    if ato_alvo == "recompor" and len(resto_pos) >= _POS_CLASSE_CHAVE and e_uuid7(resto_pos[1]):
        cls_pos = _classe_canonica(resto_pos[0])
        _cls0, chv0 = _alvo_primario_de_lote(texto, classe_padrao=cls_pos)
        return ["ensaiar", ato_alvo, cls_pos, chv0, resto_pos[1], *resto_pos[2:]], stdin_bytes
    if len(resto_pos) >= _POS_CLASSE_CHAVE:
        cls_pos = _classe_canonica(resto_pos[0])
        chv_pos = _chave_posicional(cls_pos, resto_pos[1]) if ato_alvo == "trocar" else resto_pos[1]
        if ato_alvo == "trocar":
            texto_norm = _normalizar_chave_ficha_yaml(texto, cls_pos, resto_pos[1], chv_pos)
            stdin_bytes = texto_norm.encode("utf-8")
        return ["ensaiar", ato_alvo, cls_pos, chv_pos, *resto_pos[2:]], stdin_bytes
    versao_pos = versao_validada or (resto_pos[0] if len(resto_pos) == 1 and e_uuid7(resto_pos[0]) else None)
    classe_padrao = None if versao_pos or not resto_pos else _classe_canonica(resto_pos[0])
    cls0, chv0 = _alvo_primario_de_lote(texto, classe_padrao=classe_padrao)
    argv_escritor = ["ensaiar", ato_alvo, cls0, chv0]
    if versao_pos:
        argv_escritor.append(versao_pos)
    return argv_escritor, stdin_bytes


def _preparar_criar_escritor(
    args: list[str], pos_candidatos: list[str], *, verbo: str
) -> tuple[list[str], bytes]:
    if len(pos_candidatos) > _POS_CLASSE_CHAVE:
        raise Uso(
            "criar aceita `[<classe>] [<arquivo.yaml>]`",
            onde="args",
            recebido=" ".join(args),
            proximo=f"{verbo} criar <arquivo.yaml>",
        )
    _, texto, stdin_bytes = _extrair_yaml_para_escritor(args, "criar", verbo=verbo)
    _recusar_parte(texto, f"{verbo} criar <arquivo.yaml>")
    if len(pos_candidatos) >= _POS_CLASSE_CHAVE:
        return ["criar", _classe_canonica(pos_candidatos[0]), *pos_candidatos[1:]], stdin_bytes
    classe_padrao = _classe_canonica(pos_candidatos[0]) if len(pos_candidatos) == 1 else None
    cls0, chv0 = _alvo_primario_de_lote(texto, classe_padrao=classe_padrao)
    return ["criar", cls0, chv0], stdin_bytes


def _preparar_trocar_escritor(
    args: list[str], pos_candidatos: list[str], arquivos: list[str], *, verbo: str
) -> tuple[list[str], bytes]:
    if not pos_candidatos and len(arquivos) == 1:
        _, texto, stdin_bytes = _extrair_yaml_para_escritor(args, "trocar", verbo=verbo)
        cls0, chv0 = _alvo_primario_de_lote(texto)
        return ["trocar", cls0, chv0], stdin_bytes
    if len(pos_candidatos) != _POS_TROCAR_COMPLETO:
        classe_sug = _classe_canonica(pos_candidatos[0]) if pos_candidatos else "<classe>"
        chave_sug = pos_candidatos[1] if len(pos_candidatos) >= _POS_CLASSE_CHAVE else "<chave>"
        raise Uso(
            "trocar exige `<classe> <chave> <versao> [<arquivo.yaml>]` em posição, ou `<arquivo.yaml>` com `versao` em cada item.",
            codigo="versao-ausente",
            onde="versao",
            recebido=" ".join(args) or "(vazio)",
            regra="Chamada a `trocar` sem `<versao>` em posição (salvo lote em `<arquivo.yaml>` com `versao` por item), ou com `<versao>` que não é uuid v7, para antes da Olaria.",
            proximo=_proximo_leitura_versao(verbo, classe_sug, chave_sug),
        )
    classe_sug = _classe_canonica(pos_candidatos[0])
    if not e_uuid7(pos_candidatos[2]):
        raise Uso(
            _mensagem_versao_invalida(pos_candidatos[2]),
            codigo="versao-invalida",
            onde="versao",
            recebido=pos_candidatos[2],
            regra="Chamada a `trocar` sem `<versao>` em posição (salvo lote em `<arquivo.yaml>` com `versao` por item), ou com `<versao>` que não é uuid v7, para antes da Olaria.",
            proximo=_proximo_leitura_versao(verbo, classe_sug, pos_candidatos[1]),
        )
    chave_pos = _chave_posicional(classe_sug, pos_candidatos[1])
    _, texto, _ = _extrair_yaml_para_escritor(args, "trocar", verbo=verbo)
    _recusar_parte(texto, _proximo_leitura_versao(verbo, classe_sug, chave_pos))
    texto = _normalizar_chave_ficha_yaml(texto, classe_sug, pos_candidatos[1], chave_pos)
    return ["trocar", classe_sug, chave_pos, pos_candidatos[2]], texto.encode("utf-8")


def _preparar_via_escritor(
    ato: str, args: list[str], *, verbo: str = "casa", pedido: str, como_json: bool
) -> tuple[list[str], bytes]:
    if any(a.startswith("--") for a in args):
        flag = next(a for a in args if a.startswith("--"))
        proximo_flag = f"{verbo} {ato} --help" if verbo == "casa" else f"{verbo} {ato} <arquivo.yaml>"
        raise Uso(
            f"{ato}: opção desconhecida {flag}",
            onde="flag",
            recebido=flag,
            proximo=proximo_flag,
        )
    arquivos = [item for item in args if _e_entrada_yaml(item)]
    pos_candidatos = [item for item in args if not _e_entrada_yaml(item)]
    if len(arquivos) > 1:
        raise Uso(
            f"passe apenas um arquivo `.yaml` em {ato}",
            onde="args",
            recebido=" ".join(args),
            proximo=f"{verbo} {ato} <arquivo.yaml>",
        )
    if ato == "ensaiar":
        argv_escritor, stdin_bytes = _preparar_ensaiar_escritor(args, pos_candidatos, arquivos, verbo=verbo)
    elif ato == "criar":
        argv_escritor, stdin_bytes = _preparar_criar_escritor(args, pos_candidatos, verbo=verbo)
    else:
        argv_escritor, stdin_bytes = _preparar_trocar_escritor(args, pos_candidatos, arquivos, verbo=verbo)
    if pedido:
        argv_escritor.extend(["--pedido", pedido])
    if como_json:
        argv_escritor.append("--json")
    return argv_escritor, stdin_bytes


_EXTENSOES_CAMINHO_SOLTO = (".md", ".html", ".yaml", ".yml", ".json", ".txt", ".py", ".sh")
_DOCUMENTOS_CASA = frozenset({"golden", "referencia", "html"})
_FORMATOS_GRAVAR_CASA = frozenset({"inteiro", "trecho", "patch"})
_POS_GRAVAR_MIN = 2
_POS_GRAVAR_MAX = 3


def _eh_caminho_solto(token: str) -> bool:
    limpo = token.strip()
    if not limpo:
        return False
    if "/" in limpo or "\\" in limpo or limpo.startswith((".", "~")):
        return True
    return limpo.lower().endswith(_EXTENSOES_CAMINHO_SOLTO)


def _ler_valor_flag_casa(
    args: list[str], i: int, *, flag: str, codigo: str, regra: str, msg_ausente: str
) -> tuple[str, int]:
    tok = args[i]
    if tok.startswith(f"{flag}="):
        return tok.split("=", 1)[1].strip(), i + 1
    if i + 1 >= len(args) or args[i + 1].startswith("--"):
        raise Uso(
            msg_ausente,
            codigo=codigo,
            onde=flag,
            recebido="(ausente)",
            regra=regra,
            proximo="casa gravar --help",
        )
    return args[i + 1].strip(), i + 2


def _validar_valor_flag_casa(
    valor: str | None, *, permitidos: frozenset[str], flag: str, codigo: str, regra: str, msg: str
) -> None:
    if valor is not None and valor not in permitidos:
        raise Uso(msg, codigo=codigo, onde=flag, recebido=valor, regra=regra, proximo="casa gravar --help")


def _separar_flags_gravar_casa(
    args: list[str], *, aceitar_formato: bool = False
) -> tuple[list[str], str | None, str | None]:
    pos: list[str] = []
    documento: str | None = None
    formato: str | None = None
    regra_doc = "Em `casa gravar`, `--documento` aceita apenas `golden`, `referencia` ou `html`."
    regra_fmt = "Em `casa gravar`, `--formato` aceita apenas `inteiro`, `trecho` ou `patch`."
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--documento" or tok.startswith("--documento="):
            documento, i = _ler_valor_flag_casa(
                args, i, flag="--documento", codigo="documento-invalido", regra=regra_doc,
                msg_ausente="`--documento` exige `golden`, `referencia` ou `html`.",
            )
            continue
        if aceitar_formato and (tok == "--formato" or tok.startswith("--formato=")):
            formato, i = _ler_valor_flag_casa(
                args, i, flag="--formato", codigo="conflito-de-opcoes", regra=regra_fmt,
                msg_ausente="`--formato` exige `inteiro`, `trecho` ou `patch`.",
            )
            continue
        if tok.startswith("--"):
            raise Uso(f"gravar: opção desconhecida {tok}", onde="flag", recebido=tok, proximo="casa gravar --help")
        pos.append(tok)
        i += 1
    _validar_valor_flag_casa(
        documento, permitidos=_DOCUMENTOS_CASA, flag="--documento", codigo="documento-invalido",
        regra=regra_doc, msg=f"documento `{documento}` inválido; use `golden`, `referencia` ou `html`.",
    )
    _validar_valor_flag_casa(
        formato, permitidos=_FORMATOS_GRAVAR_CASA, flag="--formato", codigo="conflito-de-opcoes",
        regra=regra_fmt, msg=f"formato `{formato}` inválido; use `inteiro`, `trecho` ou `patch`.",
    )
    return pos, documento, formato


def _alvo_gravar_casa(pos: list[str], args: list[str]) -> tuple[str, str, str | None]:
    for tok in pos:
        if _eh_caminho_solto(tok):
            raise Uso(
                f"`{tok}` parece um caminho de arquivo; passe `<classe> <chave>`.",
                codigo="caminho-solto-recusado",
                onde="alvo",
                recebido=tok,
                regra="`casa gravar` escreve apenas por chave canônica de classe com molde em platafirma-casa; caminhos soltos são recusados.",
                proximo="casa gravar --help",
            )
    if pos and ":" in pos[0] and len(pos) <= _POS_GRAVAR_MIN:
        classe = _classe_canonica(pos[0].split(":", 1)[0])
        chave = _chave_posicional(classe, pos[0])
        versao = pos[1] if len(pos) == _POS_GRAVAR_MIN else None
        return classe, chave, versao
    if len(pos) < _POS_GRAVAR_MIN or len(pos) > _POS_GRAVAR_MAX:
        raise Uso(
            "gravar exige `<classe> <chave> [<versao>] [--documento golden|referencia|html] [--formato inteiro|trecho|patch]` com entrada em stdin.",
            codigo="uso-invalido",
            onde="args",
            recebido=" ".join(args) or "(vazio)",
            regra="`casa gravar` recebe `<classe> <chave> [<versao>]` e o conteúdo em stdin (inteiro, trecho ou patch).",
            proximo="casa gravar --help",
        )
    classe = _classe_canonica(pos[0])
    chave = _chave_posicional(classe, pos[1])
    versao = pos[2] if len(pos) == _POS_GRAVAR_MAX else None
    return classe, chave, versao


def _preparar_gravar_escritor(
    args: list[str], *, pedido: str, como_json: bool
) -> tuple[list[str], bytes]:
    pos, documento, formato = _separar_flags_gravar_casa(args, aceitar_formato=True)
    classe, chave, versao = _alvo_gravar_casa(pos, args)
    texto = sys.stdin.read()
    if not texto.strip():
        raise Uso(
            "conteúdo vazio em `casa gravar`; envie o documento, trecho JSON ou patch em stdin.",
            codigo="conteudo-vazio",
            onde="stdin",
            recebido="(vazio)",
            regra="`casa gravar` exige entrada UTF-8 não vazia na entrada padrão.",
            proximo="casa gravar --help",
        )
    argv_escritor = ["gravar", classe, chave]
    if versao:
        argv_escritor.append(versao)
    if documento:
        argv_escritor.extend(["--documento", documento])
    if formato:
        argv_escritor.extend(["--formato", formato])
    if pedido:
        argv_escritor.extend(["--pedido", pedido])
    if como_json:
        argv_escritor.append("--json")
    return argv_escritor, texto.encode("utf-8")


def _carregar_escritor_ativo(verbo: str, env: dict[str, str]) -> tuple[tuple, object] | None:
    camada = _carregar_camada_escrita()
    if camada is None:
        return None
    _, _, verbo_esta_ligado, _, carregar_politica, _, _ = camada
    cfg_path = env.get("PF_ESCRITA_CONFIG") or ""
    politica = carregar_politica(Path(cfg_path)) if cfg_path else carregar_politica()
    if not verbo_esta_ligado(verbo, politica=politica):
        return None
    return camada, politica


def _executar_escritor_unico(
    ativo: tuple[tuple, object],
    verbo: str,
    argv_escritor: list[str],
    stdin_bytes: bytes,
    env: dict[str, str],
) -> Saida:
    import json

    camada, politica = ativo
    OpcoesExecucao, executar_ato_escrever, _, ler_token_descritor, _, ContextoEscrita, RecusaEscrita = camada
    prazo_ns = _prazo_ns_escritor(env)
    ctx = ContextoEscrita(
        verbo=verbo,
        cadeira="",
        sujeito=env.get("PF_SUJEITO") or "",
        sessao_id=env.get("PF_SESSAO") or "",
        ordem_id=env.get("PF_ORDEM_ID") or env.get("PF_SESSAO") or "",
        card=env.get("PF_CARD") or "",
        prazo_ns=prazo_ns,
        token=ler_token_descritor(),
    )
    sock_env = (env.get("PF_ESCRITOR_SOCKET") or "").strip()
    socket_path = Path(sock_env) if sock_env else None
    try:
        res = executar_ato_escrever(
            verbo,
            argv_escritor,
            stdin_bytes,
            opcoes=OpcoesExecucao(
                contexto=ctx,
                politica=politica,
                socket_path=socket_path,
            ),
        )
    except RecusaEscrita as exc:
        return Saida(exc.saida, "", exc.como_linha_json() + "\n")
    if "--json" in argv_escritor:
        return Saida(0, json.dumps(res.como_dict(), ensure_ascii=False) + "\n", "")
    return Saida(0, res.primeira_linha() + "\n", "")


def _garantir_worktree_casa(env: dict[str, str]) -> None:
    """Provisiona a worktree fixa de platafirma-casa antes de `casa gravar` (dt-1832)."""
    if (env.get("PF_CASA_RAIZ") or "").strip():
        return
    raiz_lib = Path(__file__).resolve().parents[2] / "lib"
    if str(raiz_lib) not in sys.path:
        sys.path.insert(0, str(raiz_lib))
    try:
        from dev.bancada import ConfigBancada, ServicoBancada, resolver_raiz_bancada
        from dev.forge import ConfigForge, Forge
        from dev.portas import ErroDev, ErroForgeServidor, ForgeIndisponivel
    except ImportError:
        return
    try:
        raiz = resolver_raiz_bancada(env)
        if not raiz.exists():
            return
        pasta = raiz / "wt" / "platafirma-casa" / "main"
        if (pasta / ".git").exists():
            return
        cadeira = env.get("PF_CADEIRA") or env.get("PF_SUJEITO") or "engenharia"
        srv = ServicoBancada(
            ConfigBancada(
                raiz_bancada=raiz,
                forge=Forge(ConfigForge(env=env)),
                cadeira=cadeira,
                env=env,
            )
        )
        srv.resolver_bancada("platafirma-casa", None)
    except (ErroDev, ErroForgeServidor, ForgeIndisponivel, OSError):
        return


def _preparar_retirar_escritor(
    args: list[str], *, pedido: str, como_json: bool
) -> list[str]:
    pos, documento, _ = _separar_flags_gravar_casa(args)
    classe, chave, versao = _alvo_gravar_casa(pos, args)
    argv_escritor = ["retirar", classe, chave]
    if versao:
        argv_escritor.append(versao)
    if documento:
        argv_escritor.extend(["--documento", documento])
    if pedido:
        argv_escritor.extend(["--pedido", pedido])
    if como_json:
        argv_escritor.append("--json")
    return argv_escritor


def _gravar_casa_via_escritor(
    args: list[str], *, pedido: str, como_json: bool, env: dict[str, str]
) -> Saida:
    import json

    argv_escritor, stdin_bytes = _preparar_gravar_escritor(args, pedido=pedido, como_json=como_json)
    ativo = _carregar_escritor_ativo("casa", env)
    if ativo is None:
        d = sd.erro_6(
            "dependencia-indisponivel",
            "casa gravar",
            "escritor",
            "`casa gravar` opera exclusivamente pelo escritor único; sem gravação direta em disco nem fallback HTTP.",
            "Habilite o escritor único para `casa` e repita a chamada.",
            "casa gravar --help",
        )
        texto = json.dumps({"erros": [d], "total": 1}, ensure_ascii=False, indent=2) + "\n" if como_json else sd.linha_de_erro(d) + "\n"
        return Saida(sd.FORA, texto)
    _garantir_worktree_casa(env)
    return _executar_escritor_unico(ativo, "casa", argv_escritor, stdin_bytes, env)


def _retirar_casa_via_escritor(
    args: list[str], *, pedido: str, como_json: bool, env: dict[str, str]
) -> Saida:
    import json

    argv_escritor = _preparar_retirar_escritor(args, pedido=pedido, como_json=como_json)
    ativo = _carregar_escritor_ativo("casa", env)
    if ativo is None:
        d = sd.erro_6(
            "dependencia-indisponivel",
            "casa retirar",
            "escritor",
            "`casa retirar` opera exclusivamente pelo escritor único; sem remoção direta em disco nem fallback HTTP.",
            "Habilite o escritor único para `casa` e repita a chamada.",
            "casa retirar --help",
        )
        texto = json.dumps({"erros": [d], "total": 1}, ensure_ascii=False, indent=2) + "\n" if como_json else sd.linha_de_erro(d) + "\n"
        return Saida(sd.FORA, texto)
    _garantir_worktree_casa(env)
    return _executar_escritor_unico(ativo, "casa", argv_escritor, b"", env)


def _tentar_via_escritor(
    ato: str,
    args: list[str],
    *,
    verbo: str = "casa",
    pedido: str,
    como_json: bool,
    env: dict[str, str],
) -> Saida | None:
    ativo = _carregar_escritor_ativo(verbo, env)
    if ativo is None:
        return None
    RecusaEscrita = ativo[0][6]
    try:
        argv_escritor, stdin_bytes = _preparar_via_escritor(
            ato, args, verbo=verbo, pedido=pedido, como_json=como_json
        )
    except RecusaEscrita as exc:
        return Saida(exc.saida, "", exc.como_linha_json() + "\n")
    return _executar_escritor_unico(ativo, verbo, argv_escritor, stdin_bytes, env)


def _nomes(cliente: Cliente, args: list, *, pedido: str = "", como_json: bool = False) -> Saida:
    if not args or args[0] not in ("abrir", "encerrar"):
        raise Uso(
            "nomes exige o sub-ato `abrir` ou `encerrar`",
            onde="sub-ato",
            recebido=args[0] if args else "",
            proximo="casa nomes abrir <termo> <chave> <origem>",
        )
    sub, resto = args[0], args[1:]
    if any(a.startswith("--") for a in resto):
        flag = next(a for a in resto if a.startswith("--"))
        raise Uso(f"nomes {sub}: opção desconhecida {flag}", onde="flag", recebido=flag,
                  proximo=f"casa nomes {sub} --help")
    if len(resto) == 1 and (resto[0] == "-" or resto[0].endswith((".json", ".yaml", ".yml"))):
        itens = _ler_lote_nomes(resto[0], sub)
    elif sub == "abrir":
        if len(resto) != 3:
            raise Uso(
                "nomes abrir exige `<termo> <chave> <origem>` (ou um arquivo .json/.yaml ou `-`)",
                onde="args",
                recebido=" ".join(resto),
                proximo="casa nomes abrir <termo> <chave> <origem>",
            )
        itens = [{"termo": resto[0], "chave": resto[1], "origem": resto[2]}]
    else:
        if len(resto) != 2:
            raise Uso(
                "nomes encerrar exige `<termo> <chave>` (ou um arquivo .json/.yaml ou `-`)",
                onde="args",
                recebido=" ".join(resto),
                proximo="casa nomes encerrar <termo> <chave>",
            )
        itens = [{"termo": resto[0], "chave": resto[1]}]
    fornada_id = pedido or novo_id()
    r = cliente.nomes(sub, itens, fornada_id, origem=f"casa nomes {sub}")
    return sd.traduzir("nomes", r.status, r.corpo, como_json=como_json, fornada=fornada_id)


def _verificar_casa(resto: list[str]) -> Saida:
    """Encaminha `casa verificar …` à camada comum em `lib/verificador`."""
    import io

    raiz_lib = Path(__file__).resolve().parents[2] / "lib"
    if str(raiz_lib) not in sys.path:
        sys.path.insert(0, str(raiz_lib))
    from verificador import executar as executar_verificador

    out = io.StringIO()
    err = io.StringIO()
    rc = executar_verificador("casa", resto, stdout=out, stderr=err)
    return Saida(rc, out.getvalue(), err.getvalue())


def executar(argv: list, env: dict | None = None, *, prog: str | None = None) -> Saida:
    """Roda uma chamada e devolve a saída, sem escrever nada."""
    do_processo = env is None
    env = dict(os.environ if env is None else env)
    if do_processo:
        from .cliente import preencher_do_cofre
        preencher_do_cofre(env)
    prog = prog or env.get("PF_PECA") or "casa"
    if prog == "casa":
        import io as _io

        raiz_lib = Path(__file__).resolve().parents[2] / "lib"
        if str(raiz_lib) not in sys.path:
            sys.path.insert(0, str(raiz_lib))
        from ajuda.servir import avaliar_pedido_ajuda, construir_recusa_ato
        from cliente_io.recusa import escrever_lista

        def _rec_json(rec: object) -> str:
            buf = _io.StringIO()
            escrever_lista([rec], fluxo=buf)  # type: ignore[list-item]
            return buf.getvalue()

        resp_aj = avaliar_pedido_ajuda("casa", argv)
        if resp_aj.atendido:
            err_txt = resp_aj.stderr
            if resp_aj.recusa is not None:
                err_txt += _rec_json(resp_aj.recusa)
            return Saida(resp_aj.saida, resp_aj.stdout, err_txt)
    if any(a in PEDIDOS_DE_AJUDA for a in argv):
        pedidas = [a for a in argv if a not in PEDIDOS_DE_AJUDA and not a.startswith("-")]
        try:
            cliente = Cliente.do_ambiente(env)
        except AmbienteIncompleto as erro:
            return ajuda_.ajuda(None, f"{erro} não está no ambiente", prog=prog)
        return ajuda_.ajuda(cliente, prog=prog, pedidas=pedidas)
    if not argv:
        return sd.erro_de_uso(
            "uso-invalido", "chamada", "",
            f"A chamada ao verbo `{prog}` exige um ato.",
            f"Consulte as formas da ajuda com `{prog} --help`.",
            f"{prog} --help",
        )
    ato, resto = argv[0], list(argv[1:])
    if prog == "casa" and ato == "verificar":
        return _verificar_casa(resto)
    args, como_json = _separar_json(resto)
    gate = _checar_gates_de_uso(ato, args, prog=prog, como_json=como_json, env=env)
    if gate is not None:
        return gate
    todos_atos = ATOS_LEITURA | ATOS_ESCRITA | ({"gravar", "retirar"} if prog == "casa" else set())
    if ato not in todos_atos:
        if prog == "casa":
            rec = construir_recusa_ato("casa", ato)
            return Saida(2, "", _rec_json(rec))
        atos_visiveis = todos_atos - {"preparar"}
        return sd.erro_de_uso(
            "ato-inexistente", "ato", ato,
            f"Os atos de `{prog}` são {', '.join(sorted(atos_visiveis))}.",
            f"Escolha um ato válido do verbo `{prog}`.",
            f"{prog} --help",
            como_json=como_json,
        )
    aviso_var = ""
    if prog in VARIANTES_VERBO or ato == "preparar":
        canonico = "ler" if ato == "preparar" else ato
        aviso_var = f"aviso: forma canônica casa {canonico}"
    try:
        pedido = ""
        if ato in ATOS_ESCRITA or (prog == "casa" and ato in ("gravar", "retirar")):
            args, pedido = _extrair_pedido(args, ato)
        elif "--pedido" in args or "--fornada" in args:
            flag = "--pedido" if "--pedido" in args else "--fornada"
            raise Uso(f"`{flag}` só vale em escrita", codigo="uso-invalido", onde="flag", recebido=flag,
                      proximo=f"casa {ato} --help")
        if prog == "casa" and ato == "gravar":
            return _gravar_casa_via_escritor(args, pedido=pedido, como_json=como_json, env=env)
        if prog == "casa" and ato == "retirar":
            return _retirar_casa_via_escritor(args, pedido=pedido, como_json=como_json, env=env)
        if ato in ("criar", "trocar", "ensaiar"):
            via_escritor = _tentar_via_escritor(
                ato, args, verbo=prog, pedido=pedido, como_json=como_json, env=env
            )
            if via_escritor is not None:
                return via_escritor
        cliente = Cliente.do_ambiente(env)
        if ato == "ler":
            return _ler(cliente, args, como_json=como_json, aviso_variante=aviso_var)
        if ato == "preparar":
            return _preparar(cliente, args, como_json=como_json, aviso_variante=aviso_var)
        if ato == "listar":
            return _listar(cliente, args, como_json=como_json, aviso_variante=aviso_var)
        if ato == "ensaiar":
            return _ensaiar(cliente, args, como_json=como_json, aviso_variante=aviso_var)
        if ato == "gerar":
            return _gerar(cliente, args, como_json=como_json, aviso_variante=aviso_var)
        if ato == "criar":
            return _criar(cliente, args, pedido=pedido, como_json=como_json)
        if ato == "trocar":
            return _trocar(cliente, args, pedido=pedido, como_json=como_json)
        if ato == "recompor":
            return _recompor(cliente, args, pedido=pedido, como_json=como_json)
        if ato == "renomear":
            return _renomear(cliente, args, pedido=pedido, como_json=como_json)
        if ato == "apagar":
            return _apagar(cliente, args, pedido=pedido, como_json=como_json)
        if ato == "transitar":
            return _transitar(cliente, args, pedido=pedido, como_json=como_json)
        if ato == "nomes":
            return _nomes(cliente, args, pedido=pedido, como_json=como_json)
    except Uso as erro:
        if prog == "casa" and erro.onde == "flag":
            from ajuda.servir import construir_recusa_flag

            rec_flag = construir_recusa_flag("casa", ato, str(erro.recebido))
            return Saida(2, "", _rec_json(rec_flag))
        return sd.erro_de_uso(erro.codigo, erro.onde, erro.recebido, erro.regra, str(erro), erro.proximo,
                              como_json=como_json)
    except AmbienteIncompleto as erro:
        return sd.ambiente_incompleto(str(erro))
    except SemConexao as erro:
        return sd.sem_conexao(env.get("OLARIA_URL", ""), str(erro))
    except SemResposta as erro:
        if ato in ATOS_ESCRITA:
            return sd.desfecho_indeterminavel(ato, Cliente.do_ambiente(env).prazo_s, pedido or "", como_json=como_json)
        return sd.sem_resposta(str(erro))
    except PrazoAcabou:
        if ato in ATOS_ESCRITA:
            return sd.desfecho_indeterminavel(ato, Cliente.do_ambiente(env).prazo_s, pedido or "", como_json=como_json)
        return sd.sem_resposta(f"prazo de {Cliente.do_ambiente(env).prazo_s:g} s acabou")
    return sd.erro_de_uso("uso-invalido", "chamada", ato, "Chamada inválida.", "Veja a ajuda.", "casa --help")


def main(argv: list | None = None, *, prog: str | None = None) -> int:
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
