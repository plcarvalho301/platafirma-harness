"""card — confere o corpo e os comentarios de um card do rastreador.

Duas reguas, pelo nivel do card:

- story e task: as secoes obrigatorias do molde;
- epico e feature: a lista de verificacao antipadroes-de-discovery, lida do
  acervo. O corpo e o two-pager (criterios T e L); os comentarios sao os tipados do
  parecer (criterios C, F2, F4 e L). So roda o criterio que a lista declara com detector;
  os de detector «leitura» (T7, C6, L5) ficam fora. Tudo sai como aviso: bloqueante e da
  F3 do epico #3365, nunca deste lint.

Texto e cura de cada criterio vem da lista servida; aqui mora so o detector, por id. A
lista que ganhar criterio novo com detector sem detector aqui sai em `avisos` (o que
ficou sem medir), nunca em silencio.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path

from .resultado import Apontamento

# ------------------------------------------------------------------ reguas

CHAVE_DISCOVERY = "antipadroes-de-discovery"
CHAVE_FORMA_DE_CARD = "forma-de-card"
ORIGINACOES_VALIDAS = frozenset({"negocio", "tecnico", "incidente"})
LIMITE_PRIMEIRA_LINHA_FC4 = 256
_TIPOS_BASE_FC4 = (
    "parecer", "buraco", "insumo", "pergunta", "decisao", "fecho",
    "requisito", "registro de negocio", "conferencia", "registro de trabalho",
)
_RE_TIPO_DECLARADO_FC4 = re.compile(r"`([^`]+)`")
_RE_LIMITE_FC4 = re.compile(r"\bat[eé]\s+(\d+)\s+(?:caracteres?|chars?)\b", re.IGNORECASE)
RE_TIPO_FC4 = re.compile(
    r"^(parecer|buraco|insumo|pergunta|decis[aã]o|fecho|requisito|registro de neg[oó]cio|confer[eê]ncia|registro de trabalho)( \(.+\))?[: ]",
    re.IGNORECASE,
)
_FC_PADRAO: dict[str, tuple[str, str]] = {
    "FC1": ("bloqueante", "Inclua a seção faltante na ordem da shape do nível"),
    "FC2": ("bloqueante", "Preencha o campo com valor válido do vocabulário"),
    "FC3": ("aviso", "Mantenha o item no inventário e retire a repetição do corpo"),
    "FC8": ("bloqueante", "Preencha no inventário o campo que falta no item apontado"),
    "FC9": ("bloqueante", "Grave a classe ou o documento na Olaria, ou declare o ato de saída no item"),
    "FC10": ("bloqueante", "Informe ao menos uma capacidade válida do catálogo oficial"),
}

# As seções obrigatórias de cada card moram na projeção compilada `rastreador.json`
# (PF_PROJECOES_DIR ou /opt/platafirma/projecoes/current/rastreador.json, com reserva em
# anterior/rastreador.json), sem consultar as oito subclasses na Olaria (regra 2026.4857.r10).
_SQL_FICHAS_DE_CLASSES = """
SELECT DISTINCT regexp_replace(f.chave_humana, '^[^:]*:', '') AS slug
  FROM casa.ficha f
  JOIN casa_leitura.linhagem_das_classes l ON l.classe_uuid = f.classe
  JOIN casa.shape anc ON anc.uuid = l.ancestral_uuid
 WHERE anc.slug = ANY($1::text[])
 ORDER BY 1
"""
_SQL_SHAPE_POR_NOME = """
SELECT 1
  FROM casa.shape s
 WHERE casa.normalizar(s.slug) = casa.normalizar($1)
    OR casa.normalizar(s.rotulo) = casa.normalizar($1)
    OR EXISTS (
         SELECT 1 FROM unnest(coalesce(s.variantes, ARRAY[]::text[])) v(v)
          WHERE casa.normalizar(v.v) = casa.normalizar($1)
       )
    OR EXISTS (
         SELECT 1 FROM casa.nome n
          WHERE n.chave = s.slug AND n.terminou IS NULL
            AND n.termo_norm = casa.normalizar($1)
       )
 LIMIT 1
"""
_SQL_FICHA_POR_NOME = """
WITH alvo_classes AS (
  SELECT l.classe_uuid
    FROM casa_leitura.linhagem_das_classes l
    JOIN casa.shape anc ON anc.uuid = l.ancestral_uuid
   WHERE $2::text IS NOT NULL AND anc.slug = $2
)
SELECT 1
  FROM casa.ficha f
 WHERE ($2::text IS NULL OR f.classe IN (SELECT classe_uuid FROM alvo_classes))
   AND (
     casa.normalizar(regexp_replace(f.chave_humana, '^[^:]*:', '')) = casa.normalizar($1)
     OR EXISTS (
          SELECT 1 FROM casa.nome n
           WHERE n.chave = f.chave_humana AND n.terminou IS NULL
             AND n.termo_norm = casa.normalizar($1)
        )
     OR EXISTS (
          SELECT 1
            FROM casa.dado d
            JOIN casa.restricao r ON r.id = d.restricao
            JOIN casa.propriedade p ON p.id = r.propriedade
           WHERE d.ficha = f.uuid
             AND (
               (p.slug = 'rotulo' AND casa.normalizar(d.valor #>> '{}') = casa.normalizar($1))
               OR (p.slug = 'variantes' AND EXISTS (
                    SELECT 1
                      FROM jsonb_array_elements_text(
                             CASE
                               WHEN jsonb_typeof(d.valor) = 'array' THEN d.valor
                               ELSE jsonb_build_array(d.valor)
                             END) vv(val)
                     WHERE casa.normalizar(vv.val) = casa.normalizar($1)
                  ))
             )
        )
   )
 LIMIT 1
"""
_PROJECAO_DIR_PADRAO = Path("/opt/platafirma/projecoes")
_RE_FLUXO_CABECALHO = re.compile(r"^\s*fluxo\s*:\s*([a-z0-9][a-z0-9-]*)", re.IGNORECASE)
ROTULOS_INVENTARIO = ("Peças", "Regras", "Produtos documentais")
ESTADOS_SO_APOSTA = {"captada"}
TIMEOUT_BUSCA = 30
RE_INVENTARIO = re.compile(
    r"^Inventário:\s*(\d+)\s+peças?,\s*(\d+)\s+regras?.*?,\s*(\d+)\s+produtos?\s+documentais?",
    re.MULTILINE,
)

# todo rotulo que abre secao no corpo, para saber onde a anterior termina
ROTULOS_TWO_PAGER = [
    "Diagnóstico", "Rumo", "Princípios", "Estado futuro",
    "Problema", "Serve a", "Solução", "Uso", "Peças", "Fora", "Resultado", "Medida", "Apetite",
    "Aberto", "Produtos documentais", "Regras", "Sai quando", "Quebra",
    # do épico de antes da diretriz: corpos gravados ainda os trazem
    "Features", "Risco aceito",
    # do esqueleto velho e dos rotulos de fonte: nao sao do molde, mas fecham a secao anterior
    "Continuidade", "Base", "Fontes",
]
ROTULOS_DE_FONTE = ["Base", "Fontes"]

# limiares da lista (L1 e L2; palpite que firma com a F1, #3407) e do L3
LIMITE_PARAGRAFO = 400
LIMITE_FRASE = 40
CODIGOS_NO_PARENTESES = 2
TIMEOUT_TAREFAS = 30
RC_INDETERMINAVEL = 5

RE_TIPO = re.compile(r"^(insumo|pergunta|buraco|requisito|decisão|fecho)( \(.+\))?[: ]")
# comentarios de delivery (registro de negocio, conferencia, registro de trabalho) tem os
# tipos da F3 e ficam fora do C1 (contraponto da lista)
PREFIXOS_DELIVERY = ("conferencia", "registro de negocio", "registro de trabalho")
RE_APOSTA = re.compile(r"^decisão \(dono\):\s*apostar", re.IGNORECASE)
RE_FECHO = re.compile(r"^\*{0,2}fecho(?:\s+#\d+)?\*{0,2}\s*:\s*\*{0,2}", re.IGNORECASE)
RE_FECHO_PROPRIO = re.compile(r"^\*{0,2}fecho\s+#(\d+)", re.IGNORECASE)
RE_FECHO_EMBUTIDO = re.compile(r"^\*{0,2}fecho\*{0,2}\s*:\s*\*{0,2}", re.IGNORECASE)


def _vocabulario_cadeiras() -> frozenset[str]:
    """Vocabulário de cadeiras obtido das fichas vigentes; sem elas, a medida é indeterminável."""
    termos: set[str] = {"dono"}
    lib_dir = str(Path(__file__).resolve().parents[2] / "lib")
    try:
        if lib_dir not in sys.path:
            sys.path.insert(0, lib_dir)
        from cliente_io.nomes_casa import carregar_secao_das_cadeiras  # noqa: PLC0415

        secao = carregar_secao_das_cadeiras()
        for slug, decl in secao.cadeiras.items():
            for candidato in (slug, *decl.nomes):
                norm = _sem_acento(candidato.strip().lower())
                if norm:
                    termos.add(norm)
                    termos.add(norm.replace("-", " "))
    except (ImportError, OSError, RuntimeError, ValueError) as e:
        raise ValueError(RC_INDETERMINAVEL, f"vocabulário de cadeiras ilegível nas fichas ({type(e).__name__})") from None
    if len(termos) <= 1:
        raise ValueError(RC_INDETERMINAVEL, "vocabulário de cadeiras vazio nas fichas vigentes")
    return frozenset(termos)


def _busca_bin() -> str:
    sob = os.environ.get("PF_LINT_BUSCA")
    if sob:
        return sob
    local = Path(__file__).resolve().parent.parent / "busca"
    return str(local) if local.exists() else "busca"


_PROJECAO_CACHE: tuple[tuple[str, int, int], dict] | None = None
_RESTRICAO_TOCA_CACHE: tuple[int, tuple[str, ...]] | None = None
_VOCABULARIO_CAPACIDADES_CACHE: dict[tuple[str, ...], frozenset[str]] = {}


def _importar_catalogo_casa():
    lib_dir = str(Path(__file__).resolve().parents[2] / "lib")
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)
    from busca.catalogo_db import ficha_da_chave  # noqa: PLC0415
    from cliente_io.retrato import Retrato  # noqa: PLC0415

    return Retrato, ficha_da_chave


def _normalizar_nivel_consulta(nivel: str) -> str:
    norm = _sem_acento((nivel or "").strip().lower())
    return "epico" if norm == "epic" else norm


def _caminhos_projecao_rastreador() -> list[Path]:
    override = (os.environ.get("PF_RASTREADOR_PROJECAO") or "").strip()
    if override:
        alvo = Path(override)
        candidatos = [alvo]
        if alvo.parent.name == "current":
            candidatos.append(alvo.parent.parent / "anterior" / alvo.name)
        return candidatos
    base_env = (os.environ.get("PF_PROJECOES_DIR") or "").strip()
    base = Path(base_env) if base_env else _PROJECAO_DIR_PADRAO
    return [base / "current" / "rastreador.json", base / "anterior" / "rastreador.json"]


def _ler_projecao_rastreador() -> dict:
    """Lê a cópia publicada `rastreador.json` em `current/` com reserva em `anterior/`."""
    global _PROJECAO_CACHE  # noqa: PLW0603
    erros: list[str] = []
    for caminho in _caminhos_projecao_rastreador():
        try:
            real = caminho.resolve(strict=True)
            st = real.stat()
        except OSError as exc:
            erros.append(f"{caminho}: {type(exc).__name__}")
            continue
        chave_cache = (str(real), st.st_mtime_ns, st.st_size)
        if _PROJECAO_CACHE is not None and _PROJECAO_CACHE[0] == chave_cache:
            return _PROJECAO_CACHE[1]
        try:
            dados = json.loads(real.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            erros.append(f"{caminho}: {type(exc).__name__}")
            continue
        if isinstance(dados, dict) and isinstance(dados.get("fluxos"), dict) and dados["fluxos"]:
            _PROJECAO_CACHE = (chave_cache, dados)
            return dados
        erros.append(f"{caminho}: estrutura sem fluxos")
    detalhe = "; ".join(erros) if erros else "nenhum caminho configurado"
    raise ValueError(
        RC_INDETERMINAVEL,
        f"cópia publicada rastreador.json ausente ou ilegível em current e anterior ({detalhe})",
    )


def _fluxo_do_cabecalho(conteudo: str | None) -> str:
    """Extrai `fluxo: <slug>` do cabeçalho do card."""
    if not conteudo:
        return ""
    for ln in _linhas_cabecalho(conteudo):
        m = _RE_FLUXO_CABECALHO.match(ln)
        if m:
            return m.group(1).strip().lower()
        if "·" in ln:
            for seg in ln.split("·"):
                ms = _RE_FLUXO_CABECALHO.match(seg)
                if ms:
                    return ms.group(1).strip().lower()
    return ""


def _resolver_fluxo(
    proj: dict,
    nivel: str,
    fluxo: str | None = None,
    conteudo: str | None = None,
) -> tuple[str, dict]:
    """Resolve o identificador e a definição do fluxo na projeção, recusando fluxo desconhecido."""
    fluxos = proj.get("fluxos") or {}
    fluxo_id = (fluxo or "").strip().lower()
    if not fluxo_id:
        fluxo_id = _fluxo_do_cabecalho(conteudo)
    nivel_norm = _normalizar_nivel_consulta(nivel)
    if not fluxo_id:
        if nivel_norm == "task":
            return "", {}
        padroes = proj.get("fluxos_padrao_por_nivel") or {}
        fluxo_id = str(padroes.get(nivel_norm) or "").strip().lower()
        if not fluxo_id and nivel_norm == "pequena-entrega":
            for fid in sorted(fluxos):
                cand = fluxos[fid]
                if isinstance(cand, dict) and "despachar_balde_pequena_entrega" in (cand.get("ganchos") or ()):
                    fluxo_id = fid
                    break
        elif not fluxo_id and nivel_norm == "ideia":
            for fid in sorted(fluxos):
                cand = fluxos[fid]
                if isinstance(cand, dict) and cand.get("nivel") == "ideia":
                    fluxo_id = fid
                    break
            if not fluxo_id:
                return "", {}
        elif not fluxo_id and nivel_norm == "incidente":
            for fid in sorted(fluxos):
                cand = fluxos[fid]
                if isinstance(cand, dict) and any(
                    isinstance(e, dict) and e.get("classe") == "incidente"
                    for e in (cand.get("estagios") or ())
                ):
                    fluxo_id = fid
                    break
    fdoc = fluxos.get(fluxo_id) if fluxo_id else None
    if not isinstance(fdoc, dict):
        raise ValueError(
            RC_INDETERMINAVEL,
            f"fluxo desconhecido na cópia publicada rastreador.json: '{fluxo_id}'",
        )
    return fluxo_id, fdoc


def _secoes_do_fluxo(fluxo_def: dict, nivel: str) -> list[dict]:
    """Seções declaradas no fluxo aplicáveis ao nível, na ordem definida."""
    nivel_norm = _normalizar_nivel_consulta(nivel)
    saida: list[dict] = []
    for sec in fluxo_def.get("secoes") or ():
        if not isinstance(sec, dict):
            continue
        niveis_s = sec.get("niveis")
        if niveis_s:
            niveis_norm = {_normalizar_nivel_consulta(str(n)) for n in niveis_s if str(n).strip()}
            if nivel_norm not in niveis_norm:
                continue
        saida.append(sec)
    saida.sort(key=lambda item: (int(item.get("ordem") or 0), str(item.get("chave") or "")))
    return saida


def _rotulos_do_fluxo(nivel: str, fluxo: str | None = None, conteudo: str | None = None) -> list[str]:
    """Rótulos declarados no fluxo para reconhecer seções sem depender da lista fixa."""
    proj = _ler_projecao_rastreador()
    _, fluxo_def = _resolver_fluxo(proj, nivel, fluxo=fluxo, conteudo=conteudo)
    vistos: list[str] = []
    for sec in _secoes_do_fluxo(fluxo_def, nivel):
        rotulo = str(sec.get("rotulo") or sec.get("chave") or "").strip()
        if rotulo and rotulo not in vistos:
            vistos.append(rotulo)
    return vistos


def _ler_classe_shape(classe: str) -> dict:
    """Lê a entrada YAML viva de `shape:<classe>` via `busca ler`."""
    chamada = f"busca ler shape:{classe}"
    try:
        proc = subprocess.run([_busca_bin(), "ler", f"shape:{classe}"], capture_output=True,
                              text=True, timeout=TIMEOUT_BUSCA, check=False)
    except (subprocess.SubprocessError, OSError) as e:
        raise ValueError(RC_INDETERMINAVEL, f"{chamada} nao respondeu ({type(e).__name__})") from None
    if proc.returncode != 0:
        primeira = (proc.stderr or proc.stdout).strip().splitlines()[:1]
        raise ValueError(RC_INDETERMINAVEL,
                         f"{chamada} saiu {proc.returncode}: {primeira[0] if primeira else ''}")
    linhas = proc.stdout.splitlines()
    if not linhas or "(parcial)" in linhas[0]:
        raise ValueError(RC_INDETERMINAVEL, f"{chamada} devolveu a shape em parte")
    corpo: list[str] = []
    for ln in linhas[1:]:
        if ln.strip() == "--":
            break
        if ln.lstrip().startswith("#"):
            continue
        corpo.append(ln)
    try:
        import yaml  # noqa: PLC0415
        doc = yaml.safe_load("\n".join(corpo)) or {}
    except Exception as e:  # noqa: BLE001
        raise ValueError(RC_INDETERMINAVEL, f"{chamada} devolveu YAML ilegível ({type(e).__name__})") from None
    for cls in doc.get("classes") or []:
        if isinstance(cls, dict) and cls.get("slug") == classe:
            return cls
    raise ValueError(RC_INDETERMINAVEL, f"shape:{classe} ausente na resposta da Olaria")


def _restricao_toca_card() -> tuple[int, tuple[str, ...]]:
    """(mínimo, classes destino) da ligação obrigatória `toca` em `shape:card` viva na Olaria."""
    global _RESTRICAO_TOCA_CACHE  # noqa: PLW0603
    if _RESTRICAO_TOCA_CACHE is not None:
        return _RESTRICAO_TOCA_CACHE
    cls = _ler_classe_shape("card")
    minimo = 0
    destinos: tuple[str, ...] = ()
    for r in cls.get("restricoes") or []:
        if isinstance(r, dict) and r.get("tipo_de_valor") == "ligacao" and r.get("propriedade") == "toca":
            minimo = int(r.get("minimo") or 0)
            destinos = tuple(str(d).strip() for d in (r.get("destinos") or []) if str(d).strip())
            break
    _RESTRICAO_TOCA_CACHE = (minimo, destinos)
    return _RESTRICAO_TOCA_CACHE


def _vocabulario_capacidades(destinos: tuple[str, ...] = ("capacidade",)) -> frozenset[str]:
    """Slugs válidos das fichas vivas das classes destino no catálogo oficial."""
    chave = tuple(str(d).strip() for d in destinos if str(d).strip())
    if not chave:
        raise ValueError(RC_INDETERMINAVEL, "classes destino da ligação toca ausentes em shape:card")
    if chave in _VOCABULARIO_CAPACIDADES_CACHE:
        return _VOCABULARIO_CAPACIDADES_CACHE[chave]
    slugs: set[str] = set()
    if os.environ.get("PF_LINT_BUSCA"):
        for cls in chave:
            chamada = f"busca listar {cls}"
            try:
                proc = subprocess.run(
                    [_busca_bin(), "listar", cls],
                    capture_output=True, text=True, timeout=TIMEOUT_BUSCA, check=False,
                )
            except (subprocess.SubprocessError, OSError) as e:
                raise ValueError(RC_INDETERMINAVEL, f"{chamada} nao respondeu ({type(e).__name__})") from None
            if proc.returncode != 0:
                primeira = (proc.stderr or proc.stdout).strip().splitlines()[:1]
                raise ValueError(
                    RC_INDETERMINAVEL,
                    f"{chamada} saiu {proc.returncode}: {primeira[0] if primeira else ''}",
                )
            for idx, ln in enumerate(proc.stdout.splitlines()):
                s = ln.strip()
                if s == "--":
                    break
                if not s or s.startswith("#"):
                    continue
                head = s.split("·", 1)[0].strip()
                if idx == 0 and (head == cls or "versão" in s.lower() or "versao" in s.lower()):
                    continue
                slug = head.split(":", 1)[1].strip() if ":" in head else head
                if slug:
                    slugs.add(slug.lower())
    else:
        try:
            Retrato, _ = _importar_catalogo_casa()
            with Retrato(prazo=float(TIMEOUT_BUSCA)) as retrato:
                linhas = retrato.consultar(_SQL_FICHAS_DE_CLASSES, list(chave))
        except Exception as e:  # noqa: BLE001
            raise ValueError(
                RC_INDETERMINAVEL,
                f"vocabulário de capacidades ilegível na Olaria ({type(e).__name__})",
            ) from None
        for row in linhas:
            slug = str(row.get("slug") or "").strip().lower()
            if slug:
                slugs.add(slug)
    if not slugs:
        raise ValueError(RC_INDETERMINAVEL, "vocabulário de capacidades vazio na Olaria")
    resultado = frozenset(slugs)
    _VOCABULARIO_CAPACIDADES_CACHE[chave] = resultado
    return resultado


def obrigatorias_do_nivel(
    nivel: str,
    estado: str,
    *,
    fluxo: str | None = None,
    conteudo: str | None = None,
) -> list[str]:
    """Rótulos das seções obrigatórias do par `(fluxo, nivel, estado)` na projeção `rastreador.json`."""
    proj = _ler_projecao_rastreador()
    _, fluxo_def = _resolver_fluxo(proj, nivel, fluxo=fluxo, conteudo=conteudo)
    estagio_norm = _norm_estado(estado) or _norm_estado(str(fluxo_def.get("estagio_inicial") or ""))
    obrigatorios: list[str] = []
    for sec in _secoes_do_fluxo(fluxo_def, nivel):
        if str(sec.get("obrigatoriedade") or "").strip().lower() != "obrigatoria":
            continue
        obrig_em = sec.get("obrigatoria_em")
        if obrig_em is not None:
            estagios_obrig = {_norm_estado(str(e)) for e in obrig_em if str(e).strip()}
            if not estagio_norm or estagio_norm not in estagios_obrig:
                continue
        rotulo = str(sec.get("rotulo") or sec.get("chave") or "").strip()
        if rotulo and rotulo not in obrigatorios:
            obrigatorios.append(rotulo)
    return obrigatorios

RE_ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
RE_ITEM_NUMERADO = re.compile(r"^\s*\d+\.\s+")
RE_LINK_ALVO = re.compile(r"\]\([^)]*\)")
RE_URL = re.compile(r"https?://\S+")
RE_CODIGO = re.compile(r"#\d+|\b(?:arq|org|ont|dt):\d+")
RE_TEM_LINK = re.compile(r"\]\(|https?://")
RE_NUMERO_CARD = re.compile(r"#\d+")

# bloco que `tarefas ler` acrescenta no fim do corpo, com uma filha por linha (emenda de
# a Quebra sai do molde, e a filha se le daqui, nao do corpo)
RE_FILHAS_CABECALHO = re.compile(r"^\s*filhas\s*(?:\([^)]*\))?\s*:\s*$")

def _tem_filha(texto: str) -> bool:
    """True com ao menos uma filha no bloco que `tarefas ler` acrescenta no fim do corpo."""
    dentro = False
    for linha in texto.splitlines():
        if RE_FILHAS_CABECALHO.match(linha):
            dentro = True
            continue
        if dentro:
            if not linha.strip():
                break
            if RE_NUMERO_CARD.search(linha):
                return True
    return False

_ACENTOS = str.maketrans("áàâãéêíóôõúçÁÀÂÃÉÊÍÓÔÕÚÇ", "aaaaeeiooouc" "AAAAEEIOOOUC")


def _sem_acento(s: str) -> str:
    return s.translate(_ACENTOS)


def _norm_estado(s: str) -> str:
    s = unicodedata.normalize("NFC", s or "").strip().lower()
    s = re.sub(r"\(.*?\)", "", s).strip()
    return _sem_acento(s).replace(" ", "-")


def _visivel(s: str) -> str:
    """O texto como se le: sem alvo de link nem URL solta."""
    return RE_URL.sub("", RE_LINK_ALVO.sub("]", s))


# ------------------------------------------------------------------ cabecalho e nivel

RE_CABECALHO = re.compile(
    r"^#?(\d+(?:\.t\d+)?|t\d+|(?:pe|dt|ac|dv)-\d+|\d{4}\.\d+\.[a-z-]+)\s+·\s+(\S+)\s+·\s+([^\[·]+)"
)
_RE_SECAO_CORPO = re.compile(r"^\s*#{2,6}\s+")
_LIMITE_LINHAS_CABECALHO = 50


def _encontrar_linha_cabecalho(texto: str) -> tuple[int, str, re.Match[str]] | None:
    for idx, linha in enumerate(texto.splitlines()[:_LIMITE_LINHAS_CABECALHO], 1):
        limpa = linha.strip()
        if _RE_SECAO_CORPO.match(limpa):
            break
        m = RE_CABECALHO.match(limpa)
        if m:
            return idx, limpa, m
    return None


def _linhas_cabecalho(texto: str) -> list[str]:
    linhas = texto.splitlines()
    achado = _encontrar_linha_cabecalho(texto)
    if achado is not None:
        saida: list[str] = []
        for ln in linhas[achado[0] - 1 :]:
            if not ln.strip():
                break
            saida.append(ln)
        return saida
    saida = []
    viu_texto = False
    for ln in linhas:
        if not ln.strip():
            if viu_texto:
                break
            continue
        viu_texto = True
        saida.append(ln)
    return saida


def ler_cabecalho(texto: str) -> dict[str, str]:
    """`#N · nivel · estado` da saida de `tarefas ler`; {} quando o texto nao a traz."""
    achado = _encontrar_linha_cabecalho(texto)
    if achado is None:
        return {}
    _, _, m = achado
    return {"numero": m.group(1), "nivel": m.group(2).strip(), "estado": m.group(3).strip()}


def _nivel_canonico(bruto: str) -> str | None:
    low = _sem_acento(bruto.lower())
    if low in ("epico", "epic"):
        return "epic"
    if low in ("feature", "story", "task", "ideia", "incidente", "pequena-entrega"):
        return low
    return None


def detectar_nivel(texto: str) -> str:
    """story, task, feature, epic ou ideia. O cabecalho `#N · nivel ·` decide; sem ele, o palpite
    pelas primeiras linhas (o titulo pode conter a palavra, e por isso vem depois)."""
    cab = ler_cabecalho(texto)
    nivel = _nivel_canonico(cab["nivel"]) if cab else None
    if nivel:
        return nivel
    primeiras = texto.splitlines()[:5]
    ordenadas = [ln for ln in primeiras if not ln.lstrip().startswith("# ")]
    ordenadas.extend(ln for ln in primeiras if ln.lstrip().startswith("# "))
    for linha in ordenadas:
        low = _sem_acento(linha.lower())
        if "pequena-entrega" in low:
            return "pequena-entrega"
        if "incidente" in low:
            return "incidente"
        if "ideia" in low:
            return "ideia"
        if "task" in low:
            return "task"
        if "feature" in low:
            return "feature"
        if "epico" in low or "epic" in low:
            return "epic"
        if "story" in low:
            return "story"
    return "story"


# ------------------------------------------------------------------ corpo em secoes

def _re_rotulo(rotulo: str) -> re.Pattern:
    r = re.escape(rotulo)
    return re.compile(
        rf"^\s*(?:"
        rf"(?:\*\*)?{r}(?:\*\*)?\s*:(?:\*\*)?\s?(.*)"
        rf"|#{{1,6}}\s+(?:\*\*)?{r}(?:\*\*)?\s*:?\s*$"
        rf"|<[Hh][1-6](?:\s[^>]*)?>\s*(?:\*\*)?{r}(?:\*\*)?\s*:?\s*</[Hh][1-6]>\s*$"
        rf"|(?:\*\*)?{r}(?:\*\*)?\s*$"
        rf")"
    )


_RES_ROTULO = {r: _re_rotulo(r) for r in ROTULOS_TWO_PAGER}


class Secao:
    __slots__ = ("linha", "linhas", "rotulo")

    def __init__(self, rotulo: str, linha: int):
        self.rotulo = rotulo
        self.linha = linha  # numero da linha do rotulo, base 1
        self.linhas: list[tuple[int, str]] = []  # (numero, texto) do conteudo, sem o rotulo

    def texto(self) -> str:
        return "\n".join(t for _, t in self.linhas)

    def nao_vazias(self) -> list[tuple[int, str]]:
        return [(n, t) for n, t in self.linhas if t.strip()]


def _rotulo_da_linha(
    linha: str,
    mapa: dict[str, re.Pattern] | None = None,
) -> tuple[str, str] | None:
    tabela = mapa if mapa is not None else _RES_ROTULO
    for rotulo, rx in tabela.items():
        m = rx.match(linha)
        if m:
            return rotulo, m.group(1) or ""
    return None


def secoes_do_corpo(
    texto: str,
    rotulos_extra: Sequence[str] | None = None,
) -> dict[str, Secao]:
    """Rotulo -> Secao. A secao vai da linha do rotulo ate o proximo rotulo, ou ate a lista
    de filhas que `tarefas ler` poe no fim. Reconhece também rótulos extras declarados pelo fluxo."""
    mapa = _RES_ROTULO
    if rotulos_extra:
        mapa = dict(_RES_ROTULO)
        for r in rotulos_extra:
            limpo = str(r or "").strip()
            if limpo and limpo not in mapa:
                mapa[limpo] = _re_rotulo(limpo)
    secoes: dict[str, Secao] = {}
    atual: Secao | None = None
    for n, linha in enumerate(texto.splitlines(), 1):
        if linha.startswith(("filhas (", "filhas:")):
            atual = None
            continue
        achou = _rotulo_da_linha(linha, mapa)
        if achou:
            rotulo, resto = achou
            atual = Secao(rotulo, n)
            secoes.setdefault(rotulo, atual)
            if resto.strip():
                atual.linhas.append((n, resto))
        elif atual is not None:
            atual.linhas.append((n, linha))
    return secoes


# ------------------------------------------------------------------ comentarios

RE_COMENTARIO = re.compile(r"^--- #(\d+) · (.+?) · (.+?) ---\s*$")


class Comentario:
    __slots__ = ("autor", "data", "id", "linhas")

    def __init__(self, cid: str, autor: str, data: str):
        self.id = cid
        self.autor = autor
        self.data = data
        self.linhas: list[str] = []

    def nao_vazias(self) -> list[tuple[int, str]]:
        return [(i, t) for i, t in enumerate(self.linhas, 1) if t.strip()]

    def primeira(self) -> str:
        nv = self.nao_vazias()
        return nv[0][1].strip() if nv else ""

    def tipo(self) -> str | None:
        m = RE_TIPO.match(self.primeira())
        return m.group(1) if m else None

    def delivery(self) -> bool:
        return _sem_acento(self.primeira().lower()).startswith(PREFIXOS_DELIVERY)

    def linha_com(self, prefixo: str) -> int | None:
        rotulo = re.escape(prefixo.rstrip(":"))
        flags = re.IGNORECASE if prefixo.islower() else 0
        rx = re.compile(rf"^\s*\**{rotulo}\**\s*:\**", flags)
        for i, t in self.nao_vazias():
            if t.strip().startswith(prefixo) or rx.match(t):
                return i
        return None


def ler_comentarios(texto: str) -> list[Comentario]:
    """A saida de `tarefas comentarios <id>` em Comentario, na ordem."""
    lista: list[Comentario] = []
    atual: Comentario | None = None
    for linha in (texto or "").splitlines():
        m = RE_COMENTARIO.match(linha)
        if m:
            atual = Comentario(m.group(1), m.group(2).strip(), m.group(3).strip())
            lista.append(atual)
        elif atual is not None:
            atual.linhas.append(linha)
    for c in lista:
        while c.linhas and not c.linhas[-1].strip():
            c.linhas.pop()
    return lista


# ------------------------------------------------------------------ contexto dos detectores

class Contexto:
    def __init__(self, alvo: str, texto: str, comentarios: list[Comentario], estado: str,
                 *, fecha_existe: bool, fluxo: str | None = None):
        self.alvo = alvo
        self.texto = texto
        self.nivel = detectar_nivel(texto)
        self.fluxo = fluxo
        try:
            rotulos_fluxo = _rotulos_do_fluxo(self.nivel, fluxo=fluxo, conteudo=texto)
        except ValueError:
            rotulos_fluxo = []
        self.secoes = secoes_do_corpo(texto, rotulos_extra=rotulos_fluxo)
        self.comentarios = comentarios
        self.estado = _norm_estado(estado)
        self.fecha_existe = fecha_existe
        self.aposta = any(RE_APOSTA.match(c.primeira()) for c in comentarios)
        self.tem_story_filha = _tem_filha(texto)
        m_inv = RE_INVENTARIO.search(texto)
        self.inventario = (
            (int(m_inv.group(1)), int(m_inv.group(2)), int(m_inv.group(3))) if m_inv else None
        )

    def discovery(self) -> list[Comentario]:
        return [c for c in self.comentarios if not c.delivery()]

    def arquivo_comentario(self, c: Comentario) -> str:
        return f"{self.alvo} comentário #{c.id}"


Achado = tuple[str, int, str]  # (arquivo, linha, detalhe)
Detector = Callable[[Contexto], list[Achado]]


def _itens(secao: Secao | None) -> list[tuple[int, str]]:
    if not secao:
        return []
    return [(n, t) for n, t in secao.linhas if RE_ITEM.match(t)]


# --- T · two-pager ---------------------------------------------------------

def _t1(ctx: Contexto) -> list[Achado]:
    exigidos = obrigatorias_do_nivel(
        "feature" if ctx.nivel == "feature" else "epico",
        ctx.estado,
        fluxo=ctx.fluxo,
        conteudo=ctx.texto,
    )
    achados = [(ctx.alvo, 1, f"rótulo «{r}:» ausente") for r in exigidos if r not in ctx.secoes]
    achados += [(ctx.alvo, ctx.secoes[r].linha, f"rótulo de fontes «{r}:» no corpo")
                for r in ROTULOS_DE_FONTE if r in ctx.secoes]
    if ctx.nivel == "feature" and ctx.estado not in ESTADOS_DE_HISTORICO:
        achados += [
            (ctx.alvo, ctx.secoes[r].linha, f"rótulo «{r}:» no corpo (vai ao inventário por `tarefas inventario`)")
            for r in ROTULOS_INVENTARIO if r in ctx.secoes
        ]
        if ctx.estado not in ESTADOS_SO_APOSTA and ctx.inventario is not None:
            pecas, _, documentos = ctx.inventario
            if pecas == 0 and documentos == 0:
                achados.append((ctx.alvo, 1, "inventário sem peça nem produto documental "
                                             "(cadastre por `tarefas inventario criar`)"))
    return achados


def _t2(ctx: Contexto) -> list[Achado]:
    s = ctx.secoes.get("Medida")
    if s and len(s.nao_vazias()) > 1:
        return [(ctx.alvo, s.linha, f"Medida em {len(s.nao_vazias())} linhas")]
    return []


_T3_FORA = [
    re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"),                # data 11/10 ou 11/10/2026
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),                           # data ISO
    RE_NUMERO_CARD,                                                 # numero de card
    re.compile(r"\b(?:arq|org|ont|dt)\s*:\s*\d+", re.IGNORECASE),   # numero de ADR e registro
    re.compile(r"\b(?:ADR|minuta)\s+\d+", re.IGNORECASE),
    re.compile(r"\b[A-Z]{1,2}\d+\b"),                               # identificador: F3, R1, D2
]


def _t3(ctx: Contexto) -> list[Achado]:
    s = ctx.secoes.get("Problema")
    if not s:
        return []
    achados = []
    for n, t in s.linhas:
        resto = _visivel(t)
        for rx in _T3_FORA:
            resto = rx.sub(" ", resto)
        m = re.search(r"\S*\d\S*", resto)
        if m:
            achados.append((ctx.alvo, n, f"número «{m.group(0)}» no Problema"))
    return achados


_T4_ABERTURAS = {"ao", "aos", "a", "as", "à", "às", "no", "nos", "na", "nas", "quando",
                 "em", "enquanto", "depois", "antes", "durante", "se", "o", "os", "um", "uma"}
_RE_INFINITIVO = re.compile(r"^[a-zà-ú]+(?:ar|er|ir)$")


def _t4(ctx: Contexto) -> list[Achado]:
    achados = []
    for n, t in _itens(ctx.secoes.get("Solução")):
        corpo = RE_ITEM.sub("", t, count=1).lstrip("[*_ ")
        palavra = re.match(r"[\wÀ-ú]+", corpo)
        if not palavra or palavra.group(0).lower() in _T4_ABERTURAS:
            continue
        w = palavra.group(0)
        if w[0].islower() or _RE_INFINITIVO.match(w.lower()):
            achados.append((ctx.alvo, n, f"item abre com «{w}», sem momento nem pessoa"))
    return achados


_T5 = [
    (re.compile(r"\b[\w.-]+@[\w./-]+"), "repo@"),
    (re.compile(r"`[^`]+`"), "identificador entre crases"),
    (re.compile(r"(?<![\w/])(?:[\w.-]+/)+[\w.-]+\.\w{1,5}\b"), "caminho de arquivo"),
]


def _t5(ctx: Contexto) -> list[Achado]:
    achados = []
    for s in ctx.secoes.values():
        for n, t in s.linhas:
            vis = _visivel(t)
            for rx, nome in _T5:
                m = rx.search(vis)
                if m:
                    achados.append((ctx.alvo, n, f"{nome} «{m.group(0)}» em {s.rotulo}"))
                    break
    return achados


def _t6(ctx: Contexto) -> list[Achado]:
    return [(ctx.alvo, n, "item de Peças sem «N.»")
            for n, t in _itens(ctx.secoes.get("Peças")) if not RE_ITEM_NUMERADO.match(t)]


_RE_T8 = re.compile(r"\b(proibid[oa]s?|nunca|não se pode)\b", re.IGNORECASE)


def _t8(ctx: Contexto) -> list[Achado]:
    s = ctx.secoes.get("Fora")
    if not s:
        return []
    return [(ctx.alvo, n, f"«{m.group(1)}» no Fora") for n, t in s.linhas if (m := _RE_T8.search(t))]


def _re_cadeira() -> re.Pattern[str]:
    cadeiras = sorted(_vocabulario_cadeiras(), key=len, reverse=True)
    return re.compile(r"\b(" + "|".join(re.escape(c) for c in cadeiras) + r")\b")


def _t9(ctx: Contexto) -> list[Achado]:
    s = ctx.secoes.get("Aberto")
    if not ctx.aposta or not s:
        return []
    rx_cadeira = _re_cadeira()
    achados = []
    for n, t in s.nao_vazias():
        low = _sem_acento(t.lower())
        if "fica aberto de proposito" not in low and not rx_cadeira.search(low):
            achados.append((ctx.alvo, n, "linha do Aberto sem cadeira nem «fica aberto de propósito»"))
    return achados


def _t10(ctx: Contexto) -> list[Achado]:
    achados = []
    prod, sol = ctx.secoes.get("Produtos documentais"), ctx.secoes.get("Solução")
    spec_servida = prod and re.search(r"\bspec\b", prod.texto(), re.IGNORECASE) and RE_TEM_LINK.search(prod.texto())
    if spec_servida and sol and not RE_TEM_LINK.search(sol.texto()):
        achados.append((ctx.alvo, sol.linha, "spec servida em Produtos documentais e Solução sem link"))
    pecas = ctx.secoes.get("Peças")
    # filha de story (emenda de 15/10/2026: a Quebra sai do molde, a filha se le do que
    # `tarefas ler` acrescenta no fim do corpo); #N conta como link: o rastreador liga o
    # numero ao card da story
    if ctx.tem_story_filha and pecas and not (RE_TEM_LINK.search(pecas.texto()) or RE_NUMERO_CARD.search(pecas.texto())):
        achados.append((ctx.alvo, pecas.linha, "feature com story filha e Peças ainda em texto, sem link nem número"))
    return achados


# --- C · comentario tipado ------------------------------------------------

def _c1(ctx: Contexto) -> list[Achado]:
    return [(ctx.arquivo_comentario(c), 1, f"primeira linha sem tipo: «{c.primeira()[:60]}»")
            for c in ctx.discovery() if not c.tipo()]


def _c2(ctx: Contexto) -> list[Achado]:
    return [(ctx.arquivo_comentario(c), 1, "buraco sem linha «Remendo:»")
            for c in ctx.discovery() if c.tipo() == "buraco" and c.linha_com("Remendo:") is None]


def _c3(ctx: Contexto) -> list[Achado]:
    return [(ctx.arquivo_comentario(c), 1, "requisito sem linha «Confere:»")
            for c in ctx.discovery() if c.tipo() == "requisito" and c.linha_com("Confere:") is None]


def _c4(ctx: Contexto) -> list[Achado]:
    return [(ctx.arquivo_comentario(c), 1, "decisão sem quem decidiu entre parênteses")
            for c in ctx.discovery()
            if c.primeira().startswith("decisão") and not re.match(r"^decisão \(.+\)", c.primeira())]


def _c5(ctx: Contexto) -> list[Achado]:
    achados = []
    for c in ctx.discovery():
        arq = ctx.arquivo_comentario(c)
        if ctx.fecha_existe and RE_FECHO_PROPRIO.match(c.primeira()):
            achados.append((arq, 1, "fecho em comentário próprio, com `tarefas comentar --fecha` no ar"))
            continue
        nv = c.nao_vazias()
        ultima = nv[-1][0] if nv else 0
        for i, t in nv:
            if not RE_FECHO_EMBUTIDO.match(t.strip()):
                continue
            if c.tipo() == "insumo":
                achados.append((arq, i, "linha «fecho:» em comentário insumo"))
            elif i != ultima:
                achados.append((arq, i, "linha «fecho:» que não é a última do comentário"))
    return achados


# DT #1363: vocabulário da casa nova — chaves de inventário (<feature>.<p|r|d><n>),
# seção Fora, chave lógica (<classe>:<slug>) ou âncora de repositório (repo@...),
# em vez dos fósseis da casa velha (`spec`, `arq:`, `org:`, `ont:`).
_RE_CHAVE_CASA_NOVA = (
    r"(?:\b\d+\.[prd]\d+\b"
    r"|\bFora\b"
    r"|(?!https?://)(?!(?:arq|org|ont):\d+\b)\b[a-z][a-z0-9-]*:[a-z0-9][a-z0-9._-]*\b)"
)
_RE_MEDIDA_CASO = re.compile(rf"[\w.-]+@|{_RE_CHAVE_CASA_NOVA}", re.IGNORECASE)


def _c7(ctx: Contexto) -> list[Achado]:
    achados = []
    for c in ctx.discovery():
        if c.tipo() != "buraco":
            continue
        i = c.linha_com("Caso:")
        if i is None:
            if c.linha_com("Tamanho:") is None:
                achados.append((ctx.arquivo_comentario(c), 1, "buraco sem linha «Caso:»"))
        else:
            apos_caso = c.linhas[i - 1].split(":", 1)[1] if ":" in c.linhas[i - 1] else c.linhas[i - 1]
            if not _RE_MEDIDA_CASO.search(apos_caso):
                achados.append(
                    (ctx.arquivo_comentario(c), i, "«Caso:» sem medida (repo@, <feature>.<p|r|d><n>, Fora ou <classe>:<slug>)")
                )
    return achados


# --- F · formalizacao (o que se le no card) -------------------------------

_RE_DESTINO = re.compile(
    rf"[\w.-]+@|{_RE_CHAVE_CASA_NOVA}|\b[DR]\d+\b"
    r"|\b(?:adr|guia|padr[aã]o|levantamento|lista|styleguide|anexo|skill|runbook|benchmark|parecer)\b",
    re.IGNORECASE,
)


def _f2(ctx: Contexto) -> list[Achado]:
    achados = []
    for c in ctx.discovery():
        for i, t in c.nao_vazias():
            s = t.strip()
            if RE_FECHO.match(s) and re.search(r"\b(formalizada|aceito)\b", s, re.IGNORECASE) \
                    and not _RE_DESTINO.search(s.split(":", 1)[1]):
                achados.append((ctx.arquivo_comentario(c), i, "fecho de formalização sem destino"))
    return achados


def _f4(ctx: Contexto) -> list[Achado]:
    if not ctx.aposta:
        return []
    fechados_fora = {m.group(1) for c in ctx.comentarios if (m := RE_FECHO_PROPRIO.match(c.primeira()))}
    return [(ctx.arquivo_comentario(c), 1, f"{c.tipo()} aberto em card com «decisão (dono): apostar e formalizar»")
            for c in ctx.discovery()
            if c.tipo() in ("pergunta", "buraco", "requisito")
            and c.linha_com("fecho:") is None and c.id not in fechados_fora]


# --- L · legibilidade -------------------------------------------------------

_L_LINHAS_FIXAS = ("Caso:", "Confere:")


def _linhas_de_prosa(arquivo: str, linhas: list[tuple[int, str]], *, comentario: bool) -> list[Achado]:
    saida: list[Achado] = []
    cerca = False
    for n, t in linhas:
        st = t.strip()
        if st.startswith("```"):
            cerca = not cerca
            continue
        fixa = comentario and (st.startswith(_L_LINHAS_FIXAS) or RE_FECHO.match(st))
        if not (cerca or st.startswith("|") or fixa):
            saida.append((arquivo, n, _visivel(t)))
    return saida


def _prosa(ctx: Contexto) -> list[Achado]:
    """(arquivo, linha, texto visivel) de toda linha de prosa: o corpo do two-pager e o
    argumento dos comentarios de discovery. Fora: bloco de codigo, tabela, linha fixa,
    a primeira linha do comentario e o fecho."""
    saida: list[Achado] = []
    if ctx.nivel != "ideia":
        for s in ctx.secoes.values():
            saida += _linhas_de_prosa(ctx.alvo, s.linhas, comentario=False)
    for c in ctx.discovery():
        saida += _linhas_de_prosa(ctx.arquivo_comentario(c), c.nao_vazias()[1:], comentario=True)
    return saida


def _l1(ctx: Contexto) -> list[Achado]:
    return [(arq, n, f"parágrafo de {len(t.strip())} caracteres sem quebra")
            for arq, n, t in _prosa(ctx) if len(t.strip()) > LIMITE_PARAGRAFO]


def _l2(ctx: Contexto) -> list[Achado]:
    achados = []
    for arq, n, t in _prosa(ctx):
        maior = max((len(f.split()) for f in re.split(r"(?<=[.!?])\s+", t.strip())), default=0)
        if maior > LIMITE_FRASE:
            achados.append((arq, n, f"frase de {maior} palavras"))
    return achados


def _l3(ctx: Contexto) -> list[Achado]:
    achados = []
    for arq, n, t in _prosa(ctx):
        grupos = [g for g in re.findall(r"\(([^()]*)\)", t) if len(RE_CODIGO.findall(g)) >= CODIGOS_NO_PARENTESES]
        corpo = RE_ITEM.sub("", t, count=1)
        if grupos:
            achados.append((arq, n, f"dois ou mais códigos no mesmo parênteses: «({grupos[0][:60]})»"))
        elif RE_CODIGO.search(corpo) and not re.search(r"[A-Za-zÀ-ú]{3,}", RE_CODIGO.sub("", corpo)):
            achados.append((arq, n, "linha só com código, sem o nome do que aponta"))
    return achados


DETECTORES: dict[str, Detector] = {
    "T1": _t1, "T2": _t2, "T3": _t3, "T4": _t4, "T5": _t5, "T6": _t6, "T8": _t8, "T9": _t9,
    "T10": _t10,
    "C1": _c1, "C2": _c2, "C3": _c3, "C4": _c4, "C5": _c5, "C7": _c7,
    "F2": _f2, "F4": _f4,
    "L1": _l1, "L2": _l2, "L3": _l3,
}
# criterios com detector na lista que nao se leem no card: F1, F5 e F6 sao do documento
# derivado (ADR e spec), F3 e da story derivada, que segue o molde inteiro
FORA_DO_CARD = {"F1", "F3", "F5", "F6"}


# ------------------------------------------------------------------ fontes externas

def _tarefas_bin() -> str:
    sob = os.environ.get("PF_LINT_TAREFAS")
    if sob:
        return sob
    local = Path(__file__).resolve().parent.parent / "tarefas"
    return str(local) if local.exists() else "tarefas"


def fecha_no_ar() -> bool:
    """`tarefas comentar --fecha` existe? Decide a terceira perna do C5.

    Verbo ilegivel conta como «nao existe»: a perna fica sem apontar, que e o lado do aviso
    que nao acusa o que pode estar certo."""
    sob = os.environ.get("PF_LINT_FECHA")
    if sob in ("0", "1"):
        return sob == "1"
    caminho = Path(_tarefas_bin())
    if not caminho.is_file():
        return False
    return "--fecha" in caminho.read_text(encoding="utf-8", errors="replace")


def _tarefas(*args: str) -> str:
    chamada = f"tarefas {' '.join(args)}"
    try:
        proc = subprocess.run([_tarefas_bin(), *args], capture_output=True, text=True,
                              timeout=TIMEOUT_TAREFAS, check=False)
    except (subprocess.SubprocessError, OSError) as e:
        raise ValueError(RC_INDETERMINAVEL, f"{chamada} nao respondeu ({type(e).__name__})") from None
    if proc.returncode != 0:
        primeira = (proc.stderr or proc.stdout).strip().splitlines()[:1]
        raise ValueError(RC_INDETERMINAVEL,
                         f"{chamada} saiu {proc.returncode}: {primeira[0] if primeira else ''}")
    return proc.stdout


_RE_PROXIMA_PAGINA_COMENTARIOS = re.compile(
    r"^\s*pr[oó]xima:\s+tarefas\s+comentarios\b.*--pagina\s+(\d+)\b",
    re.IGNORECASE | re.MULTILINE,
)
_RE_CABECALHO_PAGINA_COMENTARIOS = re.compile(
    r"^\s*p[aá]gina\s+(\d+)\s+de\s+(\d+)\b.*$",
    re.IGNORECASE | re.MULTILINE,
)
_RE_INSUMOS_OMITIDOS = re.compile(
    r"^\s*insumos\s+omitidos:\s+\d+.*$",
    re.IGNORECASE | re.MULTILINE,
)


def _limpar_moldura_comentarios(texto: str) -> str:
    """Remove linhas de paginação e resumo de insumos da saída de `tarefas comentarios`."""
    limpo = _RE_CABECALHO_PAGINA_COMENTARIOS.sub("", texto)
    limpo = _RE_PROXIMA_PAGINA_COMENTARIOS.sub("", limpo)
    limpo = _RE_INSUMOS_OMITIDOS.sub("", limpo)
    return limpo.strip()


def _carregar_comentarios_card(numero: str) -> str:
    """Percorre todas as páginas de `tarefas comentarios <numero>` sem perder comentários (DT-1870)."""
    partes: list[str] = []
    visitadas: set[int] = set()
    pagina = 1
    while True:
        visitadas.add(pagina)
        saida = (
            _tarefas("comentarios", numero)
            if pagina == 1
            else _tarefas("comentarios", numero, "--pagina", str(pagina))
        )
        if "[leitura incompleta:" in saida:
            saida = _tarefas("comentarios", numero, "--pagina", str(pagina), "--inteiro")
        partes.append(_limpar_moldura_comentarios(saida))
        m_prox = _RE_PROXIMA_PAGINA_COMENTARIOS.search(saida)
        if m_prox:
            proxima = int(m_prox.group(1))
        else:
            m_cab = _RE_CABECALHO_PAGINA_COMENTARIOS.search(saida)
            proxima = int(m_cab.group(1)) + 1 if (m_cab and int(m_cab.group(1)) < int(m_cab.group(2))) else 0
        if proxima <= pagina or proxima in visitadas:
            break
        pagina = proxima
    return "\n\n".join(p for p in partes if p)


# ------------------------------------------------------------------ verificacao

# o titulo e o rotulo onde se clica, ate 60 caracteres, em todo
# nivel. Aviso, nunca bloqueante (#3887). Codigo opaco (serie de ADR, minuta, numero de card,
# secao § ou codigo interno de regra/item como F4, H2, AP8, C1) mora no corpo, nao no titulo.
LIMITE_TITULO = 60
CURA_TITULO = "o título é o rótulo onde se clica; a lista do que entra vai ao corpo"
CURA_TITULO_CODIGO = "o código mora no corpo; o título diz o que o card entrega"
RE_CODIGO_TITULO = re.compile(
    r"#\d+\b"
    r"|(?i:\b(?:arq|org|ont|seg|infra|integracao|dt)\s*:\s*\d+\b)"
    r"|(?i:\b(?:adr|minuta)\s+\d+\b)"
    r"|§\s*\d+(?:\.\d+)*"
    r"|\b[A-Z]{1,2}\d+\b"
)

def ler_titulo(texto: str) -> str | None:
    """O titulo da saida de `tarefas ler`: a linha `# <titulo>` no topo. None sem ela: o lint
    nao adivinha titulo de arquivo ou stdin que nao a traz."""
    for linha in texto.splitlines()[:3]:
        if linha.startswith("# "):
            return linha[2:].strip() or None
    return None

def _conferir_titulo(nome_alvo: str, conteudo: str) -> list[Apontamento]:
    titulo = ler_titulo(conteudo)
    if titulo is None:
        return []
    achados: list[Apontamento] = []
    if len(titulo) > LIMITE_TITULO:
        achados.append(Apontamento(
            nome_alvo, 1,
            f"título com {len(titulo)} caracteres, acima do teto de {LIMITE_TITULO}",
            CURA_TITULO,
            severidade="aviso",
            id="CARD_TITULO",
        ))
    m = RE_CODIGO_TITULO.search(titulo)
    if m:
        achados.append(Apontamento(
            nome_alvo, 1,
            f"título com código opaco «{m.group(0)}» sem significado próprio fora da origem",
            CURA_TITULO_CODIGO,
            severidade="aviso",
            id="CARD_TITULO_CODIGO",
        ))
    return achados

# cada linha do bloco Regras da feature aponta o
# R da spec ou o D da ADR de onde sai. Aviso, como o titulo. A feature sem o bloco nao se
# aponta: a formalizada antes da emenda nao volta, e o lint nao sabe a data da formalizacao.
RE_ORIGEM_DA_REGRA = re.compile(r"\b[RD]\d+\b")
RE_REGRAS_NENHUMA = re.compile(r"^\s*nenhuma\b", re.IGNORECASE)
CURA_REGRAS = "cada regra aponta o R<n> da spec ou o D<n> da ADR de onde sai"

def _conferir_regras(nome_alvo: str, conteudo: str) -> list[Apontamento]:
    secao = secoes_do_corpo(conteudo).get("Regras")
    if secao is None:
        return []
    return [Apontamento(nome_alvo, n, "linha de Regras sem o R ou o D de onde sai", CURA_REGRAS,
                        severidade="aviso", id="CARD_REGRAS")
            for n, t in secao.nao_vazias()
            if not RE_ORIGEM_DA_REGRA.search(_visivel(t)) and not RE_REGRAS_NENHUMA.match(t)]

# a lista do que fazer da story mora nas tasks
# filhas dela, com estado, e não no corpo. Story com `Tarefas:` ou `Unidades:` no corpo sai com
# aviso, nunca bloqueante. Story em estado terminal é histórico (as listas das stories que já
# existem ficam no corpo e não migram) e não se aponta; sem estado lido (arquivo, stdin), aponta.
ROTULOS_FORA_DO_CORPO = ("Tarefas", "Unidades")
ESTADOS_DE_HISTORICO = {"entregue", "cancelada", "encerrada", "descartada", "recusada"}
CURA_TASKS = ("o passo da story é task filha dela: `tarefas criar \"<o que fazer>\" --nivel task "
              "--pai <story>`; Tarefas e Unidades saíram do corpo")


def _conferir_tasks_no_lugar_da_lista(nome_alvo: str, conteudo: str, estado: str) -> list[Apontamento]:
    if _norm_estado(estado) in ESTADOS_DE_HISTORICO:
        return []
    achados = []
    for n, linha in enumerate(conteudo.splitlines(), 1):
        for rotulo in ROTULOS_FORA_DO_CORPO:
            if re.match(rf"^\s*(?:\*\*)?{rotulo}(?:\*\*)?\s*:", linha):
                achados.append(Apontamento(
                    nome_alvo, n,
                    f"story com «{rotulo}:» no corpo: a lista do que fazer mora nas tasks dela",
                    CURA_TASKS, severidade="aviso", id=f"CARD_{rotulo.upper()}_NO_CORPO"))
                break
    return achados


def conferir_discovery(nome_alvo: str, conteudo: str, comentarios: list[Comentario], lista: dict,
                       estado: str = "", *, fecha_existe: bool = False,
                       fluxo: str | None = None) -> tuple[list[Apontamento], list[str]]:
    """Roda os detectores literais da lista sobre o two-pager e os comentarios.
    Devolve (apontamentos, avisos); avisos e o que a lista pede e o lint nao mede."""
    ctx = Contexto(nome_alvo, conteudo, comentarios, estado, fecha_existe=fecha_existe, fluxo=fluxo)
    apontamentos: list[Apontamento] = []
    avisos: list[str] = []
    for item in lista.get("itens", []):
        cid = (item.get("id") or "").strip()
        detector_lista = _sem_acento((item.get("detector") or "").strip().lower())
        if not cid or detector_lista == "leitura" or cid in FORA_DO_CARD:
            continue
        if ctx.nivel == "ideia" and cid.startswith("T"):
            continue
        detector = DETECTORES.get(cid)
        if detector is None:
            avisos.append(f"{cid} tem detector na lista e nao tem no lint card: nao medido")
            continue
        o_que = (item.get("o_que_fere") or cid).strip()
        cura = (item.get("cura") or "ver a lista antipadroes-de-discovery").strip()
        apontamentos += [Apontamento(arquivo, linha, f"{cid} {o_que} [{detalhe}]", cura,
                                     severidade="aviso", id=cid)
                         for arquivo, linha, detalhe in detector(ctx)]
    return apontamentos, avisos


_RE_CARREGAR_NUM = re.compile(r"^(?:card:)?#?(\d+(?:\.t\d+)?)$", re.IGNORECASE)
_RE_CARREGAR_PE = re.compile(r"^(?:card:)?(pe-\d+|\d{4}\.\d+\.pe)$", re.IGNORECASE)


def _carregar(alvo: str, raiz: Path | str | None) -> tuple[str, str] | Apontamento:
    """(conteudo, nome do alvo) de arquivo, stdin ou chave de card; Apontamento se o arquivo
    nao se le."""
    limpo = alvo.strip()
    numero = _RE_CARREGAR_NUM.fullmatch(limpo)
    if numero:
        return _tarefas("ler", numero.group(1)), f"#{numero.group(1)}"
    pe = _RE_CARREGAR_PE.fullmatch(limpo)
    if pe:
        chave_pe = pe.group(1).lower()
        return _tarefas("ler", chave_pe), chave_pe
    if alvo == "-":
        return sys.stdin.read(), "-"
    caminho = Path(alvo)
    if not caminho.is_absolute() and raiz:
        caminho = Path(raiz) / alvo
    try:
        return caminho.read_text(encoding="utf-8", errors="replace"), alvo
    except OSError as e:
        return Apontamento(alvo, 1, f"nao consegui ler arquivo do card: {e}",
                           "fornecer arquivo legivel, '-' para stdin ou o numero do card",
                           severidade="bloqueante")


def _meta_fc(itens_por_id: dict[str, dict], cid: str) -> tuple[str, str]:
    item = itens_por_id.get(cid, {})
    sev_padrao, cura_padrao = _FC_PADRAO[cid]
    sev = str(item.get("severidade") or sev_padrao).strip().lower()
    cura = str(item.get("cura") or cura_padrao).strip()
    return ("bloqueante" if sev == "bloqueante" else "aviso"), cura


def _linha_rotulo(linhas: list[str], rotulo: str) -> int | None:
    rx = _re_rotulo(rotulo)
    for idx, ln in enumerate(linhas, 1):
        if rx.match(ln):
            return idx
    return None


def _fc1_secoes(
    nome_alvo: str, conteudo: str, nivel: str, estado: str, itens_por_id: dict[str, dict],
    *, fluxo: str | None = None,
) -> list[Apontamento]:
    sev, cura = _meta_fc(itens_por_id, "FC1")
    obrigatorios = obrigatorias_do_nivel(
        _sem_acento(nivel), estado, fluxo=fluxo, conteudo=conteudo,
    )
    linhas = conteudo.splitlines()
    apontamentos: list[Apontamento] = []
    for rotulo in obrigatorios:
        if _linha_rotulo(linhas, rotulo) is None:
            apontamentos.append(Apontamento(
                nome_alvo, 1,
                f"FC1 secao obrigatoria '{rotulo}' ausente no corpo de {nivel}",
                cura, severidade=sev, id="FC1",
            ))
    return apontamentos


def _fc2_metadados(
    nome_alvo: str, conteudo: str, nivel: str, itens_por_id: dict[str, dict],
) -> list[Apontamento]:
    if nivel not in ("feature", "story"):
        return []
    achado = _encontrar_linha_cabecalho(conteudo)
    if achado is None:
        return []
    num_linha, linha_cab, _ = achado

    campos: dict[str, str] = {}
    for seg in linha_cab.split("·")[3:]:
        if ":" not in seg:
            continue
        k, v = seg.split(":", 1)
        campos[_sem_acento(k.strip().lower())] = _sem_acento(v.strip().lower())

    sev, cura = _meta_fc(itens_por_id, "FC2")
    exigidos = ("cadeira", "originacao", "executor") if nivel == "story" else ("cadeira", "originacao")
    cadeiras_validas = _vocabulario_cadeiras()
    apontamentos: list[Apontamento] = []
    for campo in exigidos:
        val = campos.get(campo, "")
        if not val:
            apontamentos.append(Apontamento(
                nome_alvo, num_linha,
                f"FC2 metadado obrigatorio '{campo}' ausente no cabecalho de {nivel}",
                cura, severidade=sev, id="FC2",
            ))
            continue
        validos = ORIGINACOES_VALIDAS if campo == "originacao" else cadeiras_validas
        if val not in validos:
            apontamentos.append(Apontamento(
                nome_alvo, num_linha,
                f"FC2 metadado '{campo}' fora do vocabulario: '{val}'",
                cura, severidade=sev, id="FC2",
            ))
    return apontamentos


def _fc3_inventario(
    nome_alvo: str, conteudo: str, nivel: str, itens_por_id: dict[str, dict],
) -> list[Apontamento]:
    if nivel != "feature" or not RE_INVENTARIO.search(conteudo):
        return []
    sev, cura = _meta_fc(itens_por_id, "FC3")
    secoes = secoes_do_corpo(conteudo)
    apontamentos: list[Apontamento] = []
    for rotulo in ROTULOS_INVENTARIO:
        sec = secoes.get(rotulo)
        if sec and sec.nao_vazias():
            apontamentos.append(Apontamento(
                nome_alvo, sec.linha,
                f"FC3 secao '{rotulo}' duplicada no corpo da feature com inventario",
                cura, severidade=sev, id="FC3",
            ))
    return apontamentos


def _regex_tipo_fc4(itens_por_id: dict[str, dict]) -> re.Pattern[str]:
    """Compila o padrão de tipos aceitos por FC4 derivando da lista declarada no gabarito."""
    tipos = set(_TIPOS_BASE_FC4)
    desc = str((itens_por_id.get("FC4") or {}).get("o_que_fere") or "")
    for bruto in _RE_TIPO_DECLARADO_FC4.findall(desc):
        norm = _sem_acento(bruto.strip().lower())
        if norm:
            tipos.add(norm)
    alternativas = "|".join(re.escape(t) for t in sorted(tipos, key=len, reverse=True))
    return re.compile(rf"^({alternativas})( \(.+\))?[: ]", re.IGNORECASE)


def _limite_primeira_linha_fc4(itens_por_id: dict[str, dict]) -> int:
    """Deriva o teto de caracteres de FC4 do texto declarado no gabarito, com fallback padrão."""
    desc = str((itens_por_id.get("FC4") or {}).get("o_que_fere") or "")
    m = _RE_LIMITE_FC4.search(desc)
    if m:
        valor = int(m.group(1))
        if valor > 0:
            return valor
    return LIMITE_PRIMEIRA_LINHA_FC4


def _fc4_fc5_comentarios(
    nome_alvo: str, lista_comentarios: list[Comentario], itens_por_id: dict[str, dict],
) -> list[Apontamento]:
    """Incidente #5046 (política 0007): comentários nunca bloqueiam nem geram regra de negócio."""
    _ = (nome_alvo, lista_comentarios, itens_por_id)
    return []


_ESTADOS_ANTES_DA_FORMALIZACAO = frozenset({"captada", "em lapidacao"})
_ESTADOS_DE_ENTREGA = frozenset({"em homologacao"})


def _estado_espacado(estado: str) -> str:
    return _norm_estado(estado).replace("-", " ").replace("_", " ")


def _existe_no_retrato(retrato, ficha_da_chave, chave: str) -> bool:
    if ficha_da_chave(retrato, chave) is not None:
        return True
    prefixo, sep, resto = chave.partition(":")
    if sep:
        classe_filtro = "shape" if prefixo in ("shape", "classe") else prefixo
        termo = resto.strip()
    else:
        classe_filtro = None
        termo = chave.strip()
    if not termo:
        return False
    if classe_filtro in (None, "shape") and retrato.consultar(_SQL_SHAPE_POR_NOME, termo):
        return True
    if classe_filtro != "shape":
        return bool(retrato.consultar(_SQL_FICHA_POR_NOME, termo, classe_filtro))
    return False


def _existe_na_olaria(chave: str, *, retrato=None, ficha_da_chave=None) -> bool:
    """Confere existência pela chave exata e, se não achar, pelo nome com variante na Olaria."""
    if retrato is not None and ficha_da_chave is not None:
        try:
            return _existe_no_retrato(retrato, ficha_da_chave, chave)
        except Exception as e:  # noqa: BLE001
            raise ValueError(RC_INDETERMINAVEL, f"consulta de {chave} na Olaria falhou ({type(e).__name__})") from None
    if os.environ.get("PF_LINT_BUSCA"):
        try:
            proc = subprocess.run([_busca_bin(), "ler", chave], capture_output=True, text=True,
                                  timeout=TIMEOUT_BUSCA, check=False)
        except (subprocess.SubprocessError, OSError) as e:
            raise ValueError(RC_INDETERMINAVEL, f"busca ler {chave} nao respondeu ({type(e).__name__})") from None
        if proc.returncode in (0, 1):
            return proc.returncode == 0
        raise ValueError(RC_INDETERMINAVEL, f"busca ler {chave} saiu {proc.returncode}")
    try:
        Retrato, fn_ficha = _importar_catalogo_casa()
        with Retrato(prazo=float(TIMEOUT_BUSCA)) as ret:
            return _existe_no_retrato(ret, fn_ficha, chave)
    except Exception as e:  # noqa: BLE001
        raise ValueError(RC_INDETERMINAVEL, f"consulta de {chave} na Olaria falhou ({type(e).__name__})") from None


def _inventario_da_feature(numero: str) -> dict[str, list[dict]]:
    """Os itens do inventário pela API do rastreador (`GET /itens/<n>/inventario`)."""
    from .esteira import FonteIndisponivel  # noqa: PLC0415
    from .servico import _LeitorRastreadorReal  # noqa: PLC0415
    try:
        dados = _LeitorRastreadorReal()._get_json(f"/itens/{numero}/inventario")
    except FonteIndisponivel as e:
        raise ValueError(RC_INDETERMINAVEL, f"inventario da feature #{numero} ilegivel: {e}") from None
    itens = (dados or {}).get("itens")
    if not isinstance(itens, dict):
        return {}
    return {k: [r for r in v if isinstance(r, dict)] for k, v in itens.items() if isinstance(v, list)}


def _fc8_fc9_inventario(
    nome_alvo: str, nivel: str, estado: str, itens_por_id: dict[str, dict],
    *, fluxo: str | None = None, conteudo: str | None = None,
) -> list[Apontamento]:
    """FC8: inventário fechado na saída da lapidação. FC9: inventário entregável contra as
    classes vivas da Olaria; o produto documental de ato `sai` dispensa a existência do `sobre`,
    porque a feature que retira a classe a apaga da Olaria antes de entregar."""
    numero = re.sub(r"^(?:card:)?#?", "", nome_alvo.strip())
    est = _estado_espacado(estado)
    if nivel != "feature" or not numero.isdigit() or est in _ESTADOS_ANTES_DA_FORMALIZACAO:
        return []
    sev8, cura8 = _meta_fc(itens_por_id, "FC8")
    sev9, cura9 = _meta_fc(itens_por_id, "FC9")
    if est not in _ESTADOS_DE_ENTREGA:
        sev9 = "aviso"
    inv = _inventario_da_feature(numero)
    pecas, regras, docs = inv.get("pecas", []), inv.get("regras", []), inv.get("documentos", [])
    fluxo_ef = (fluxo or "").strip().lower() or _fluxo_do_cabecalho(conteudo)
    if est in ("em homologacao", "formalizada") and fluxo_ef in ("", "especificar-entregas") and not pecas and not regras and not docs:
        return []
    achados: list[Apontamento] = []

    def fc8(item: str, falta: str) -> None:
        achados.append(Apontamento(nome_alvo, 1, f"FC8 inventario aberto: {item} sem {falta}",
                                   cura8, severidade=sev8, id="FC8"))

    def fc9(item: str, motivo: str) -> None:
        achados.append(Apontamento(nome_alvo, 1, f"FC9 inventario nao entregavel: {item} {motivo}",
                                   cura9, severidade=sev9, id="FC9"))

    if not pecas and not docs:
        fc8("o inventario esta vazio,", "peca nem produto documental")
    numeros_pecas = {str(p.get("numero")) for p in pecas}
    for p in pecas:
        ref = str(p.get("chave") or f"p{p.get('numero')}")
        for campo in ("descricao", "classe_declarada"):
            if not str(p.get(campo) or "").strip():
                fc8(f"peca {ref}", campo)
    for r in regras:
        ref = str(r.get("chave") or f"r{r.get('numero')}")
        for campo in ("frase", "porque", "casos"):
            if not r.get(campo):
                fc8(f"regra {ref}", campo)
        if not r.get("feature_inteira") and str(r.get("peca_numero")) not in numeros_pecas:
            fc8(f"regra {ref}", "peca que ela rege nem feature inteira")
    for d in docs:
        ref = str(d.get("chave") or f"d{d.get('numero')}")
        for campo in ("descricao", "classe_declarada", "ato_documental", "sobre"):
            if not str(d.get(campo) or "").strip():
                fc8(f"produto documental {ref}", campo)
    cache_olaria: dict[str, bool] = {}

    def _checar_olaria(ch: str, ret=None, fn=None) -> bool:
        if ch not in cache_olaria:
            cache_olaria[ch] = _existe_na_olaria(ch, retrato=ret, ficha_da_chave=fn)
        return cache_olaria[ch]

    def _conferir_itens_olaria(ret=None, fn=None) -> None:
        for item, tipo in [(p, "peca") for p in pecas] + [(d, "produto documental") for d in docs]:
            ref = str(item.get("chave") or item.get("numero"))
            classe = str(item.get("classe_declarada") or "").strip()
            if classe and not _checar_olaria(f"shape:{classe}", ret, fn):
                fc9(f"{tipo} {ref}", f"declara a classe {classe}, ausente na Olaria")
        for d in docs:
            sobre = str(d.get("sobre") or "").strip()
            if sobre and str(d.get("ato_documental") or "") != "sai" and not _checar_olaria(sobre, ret, fn):
                fc9(f"produto documental {d.get('chave') or d.get('numero')}",
                    f"aponta {sobre}, que nao resolve na Olaria")

    if os.environ.get("PF_LINT_BUSCA"):
        _conferir_itens_olaria()
    else:
        try:
            Retrato, fn_ficha = _importar_catalogo_casa()
            with Retrato(prazo=float(TIMEOUT_BUSCA)) as ret:
                _conferir_itens_olaria(ret, fn_ficha)
        except ValueError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ValueError(RC_INDETERMINAVEL, f"consulta a Olaria falhou ({type(e).__name__})") from None
    return achados


_RE_LINHA_CAPACIDADES = re.compile(r"^\s*capacidades\s*:\s*(.*)$", re.IGNORECASE)
_RE_ALVO_CARD_NUM = re.compile(r"^(?:card:)?#?(\d+)$", re.IGNORECASE)
_RE_ALVO_CARD_PUB = re.compile(r"^(?:card:)?(\d{4})\.(\d+)(?:\.t(\d+))?$", re.IGNORECASE)
_RE_ALVO_TASK = re.compile(r"^(?:card:)?(?:(\d+)\.)?t(\d+)$", re.IGNORECASE)
_RE_ALVO_PE = re.compile(r"^(?:card:)?(?:(?:pe|dt)-(\d+)|\d{4}\.(\d+)\.pe)$", re.IGNORECASE)


def _capacidades_do_cabecalho(conteudo: str) -> list[str]:
    """Extrai slugs de capacidades do cabeçalho do card."""
    brutos: list[str] = []
    for ln in _linhas_cabecalho(conteudo):
        m = _RE_LINHA_CAPACIDADES.match(ln)
        if m:
            brutos.append(m.group(1))
            continue
        if "·" in ln:
            for seg in ln.split("·"):
                ms = _RE_LINHA_CAPACIDADES.match(seg)
                if ms:
                    brutos.append(ms.group(1))
    caps: list[str] = []
    for trecho in brutos:
        for pedaco in trecho.split(","):
            slug = pedaco.strip()
            if slug.lower().startswith("capacidade:"):
                slug = slug.split(":", 1)[1].strip()
            slug = slug.lower()
            if slug and slug not in caps:
                caps.append(slug)
    return caps


def _eh_card_persistido(nome_alvo: str, conteudo: str) -> bool:
    """True quando o alvo identifica card já gravado (nunca `rascunho:` nem número 0)."""
    alvo = (nome_alvo or "").strip()
    if alvo.lower().startswith("rascunho:"):
        return False
    m = _RE_ALVO_CARD_NUM.match(alvo)
    if m:
        return int(m.group(1)) > 0
    m = _RE_ALVO_CARD_PUB.match(alvo)
    if m:
        return int(m.group(2)) > 0
    m = _RE_ALVO_TASK.match(alvo)
    if m:
        return int(m.group(2)) > 0 and (m.group(1) is None or int(m.group(1)) > 0)
    m = _RE_ALVO_PE.match(alvo)
    if m:
        return int(m.group(1) or m.group(2)) > 0
    cab = ler_cabecalho(conteudo)
    num = cab.get("numero", "")
    return num.isdigit() and int(num) > 0


def _fc10_capacidades(
    nome_alvo: str, conteudo: str, nivel: str, itens_por_id: dict[str, dict],
) -> list[Apontamento]:
    """FC10: ligação obrigatória `toca` de capacidades segundo `shape:card` e fichas vivas."""
    minimo, destinos = _restricao_toca_card()
    if minimo <= 0:
        return []
    sev, cura = _meta_fc(itens_por_id, "FC10")
    caps = _capacidades_do_cabecalho(conteudo)
    persistido = _eh_card_persistido(nome_alvo, conteudo)
    if not caps:
        if nivel == "task":
            return []
        if persistido:
            return [Apontamento(
                nome_alvo, 1,
                "FC10 card histórico sem capacidades gravadas (dispensa histórica)",
                cura, severidade="aviso", id="FC10",
            )]
        return [Apontamento(
            nome_alvo, 1,
            f"FC10 card sem capacidades (mínimo {minimo} na ligação toca de shape:card)",
            cura, severidade=sev, id="FC10",
        )]
    validas = _vocabulario_capacidades(destinos)
    achados: list[Apontamento] = []
    for cap in caps:
        if cap not in validas:
            achados.append(Apontamento(
                nome_alvo, 1,
                f"FC10 capacidade fora do catálogo oficial: '{cap}'",
                cura, severidade=sev, id="FC10",
            ))
    if nivel != "task" and len(caps) < minimo:
        achados.append(Apontamento(
            nome_alvo, 1,
            f"FC10 card com menos capacidades do que o mínimo ({len(caps)} < {minimo} em shape:card)",
            cura, severidade=("aviso" if persistido else sev), id="FC10",
        ))
    return achados


def verificar_forma_de_card(
    alvo: str = "-",
    texto: str | None = None,
    raiz: Path | str | None = None,
    *,
    comentarios: str | None = None,
    lista: dict | None = None,
    fluxo: str | None = None,
    estado_destino: str | None = None,
) -> tuple[list[Apontamento], str, int | None, list[str]]:
    """Aplica os itens FC1–FC3 e FC8–FC10 do gabarito `forma-de-card` sobre o card (sem comentários, #5046)."""
    _ = comentarios
    alvo = alvo or "-"
    if texto is not None:
        conteudo, nome_alvo = texto, alvo
    else:
        carregado = _carregar(alvo, raiz)
        if isinstance(carregado, Apontamento):
            return [carregado], CHAVE_FORMA_DE_CARD, 1, []
        conteudo, nome_alvo = carregado

    if lista is None:
        from .lista import resolver_lista
        lista = resolver_lista(CHAVE_FORMA_DE_CARD)
        if not lista:
            raise ValueError(RC_INDETERMINAVEL, f"gabarito '{CHAVE_FORMA_DE_CARD}' nao servido pelo acervo")

    itens_por_id = {
        str(it.get("id") or "").strip(): it
        for it in (lista.get("itens") or [])
        if str(it.get("id") or "").strip()
    }
    nivel = detectar_nivel(conteudo)
    estado = ler_cabecalho(conteudo).get("estado", "")
    estado_inv = (
        estado_destino.strip()
        if isinstance(estado_destino, str) and estado_destino.strip()
        else (os.environ.get("PF_LINT_ESTADO_DESTINO") or "").strip() or estado
    )
    apontamentos: list[Apontamento] = []
    apontamentos += _fc1_secoes(nome_alvo, conteudo, nivel, estado_inv, itens_por_id, fluxo=fluxo)
    apontamentos += _fc2_metadados(nome_alvo, conteudo, nivel, itens_por_id)
    apontamentos += _fc3_inventario(nome_alvo, conteudo, nivel, itens_por_id)
    apontamentos += _fc8_fc9_inventario(
        nome_alvo, nivel, estado_inv, itens_por_id, fluxo=fluxo, conteudo=conteudo,
    )
    apontamentos += _fc10_capacidades(nome_alvo, conteudo, nivel, itens_por_id)
    return apontamentos, CHAVE_FORMA_DE_CARD, (lista.get("rev") or 1), []


def verificar_card_regua(
    alvo: str = "-",
    texto: str | None = None,
    raiz: Path | str | None = None,
    *,
    comentarios: str | None = None,
    lista: dict | None = None,
    fecha_existe: bool | None = None,
    fluxo: str | None = None,
) -> tuple[list[Apontamento], str, int | None, list[str]]:
    """(apontamentos, chave da regua, rev, avisos).

    `alvo` e arquivo, '-' (stdin) ou numero de card (`3408` ou `#3408`): com numero, o corpo
    vem de `tarefas ler` e os comentarios de `tarefas comentarios`. Erro de fonte levanta
    ValueError(rc, msg), com rc 5 (indeterminavel), como as outras classes."""
    if lista is not None and lista.get("id") == CHAVE_FORMA_DE_CARD:
        return verificar_forma_de_card(
            alvo=alvo, texto=texto, raiz=raiz, comentarios=comentarios, lista=lista, fluxo=fluxo,
        )

    alvo = alvo or "-"
    if texto is not None:
        conteudo, nome_alvo = texto, alvo
    else:
        carregado = _carregar(alvo, raiz)
        if isinstance(carregado, Apontamento):
            return [carregado], CHAVE_DISCOVERY, None, []
        conteudo, nome_alvo = carregado

    nivel = detectar_nivel(conteudo)
    titulo = _conferir_titulo(nome_alvo, conteudo)
    if nivel in ("story", "task"):
        # R41 (#4223): a lista do que fazer da story mora nas tasks, e o corpo novo não a traz
        listas = (_conferir_tasks_no_lugar_da_lista(
            nome_alvo, conteudo, ler_cabecalho(conteudo).get("estado", ""))
            if nivel == "story" else [])
        return titulo + listas, CHAVE_DISCOVERY, None, []

    if lista is None:
        from .lista import resolver_lista
        lista = resolver_lista(CHAVE_DISCOVERY)
        if not lista:
            raise ValueError(RC_INDETERMINAVEL, f"lista de verificacao '{CHAVE_DISCOVERY}' nao servida pelo acervo")
    if comentarios is None and texto is None:
        if nome_alvo.startswith("#"):
            comentarios = _carregar_comentarios_card(nome_alvo[1:])
        elif _RE_CARREGAR_PE.fullmatch(nome_alvo):
            comentarios = _carregar_comentarios_card(nome_alvo)
    if fecha_existe is None:
        fecha_existe = fecha_no_ar()
    estado = ler_cabecalho(conteudo).get("estado", "")
    apontamentos, avisos = conferir_discovery(
        nome_alvo, conteudo, ler_comentarios(comentarios or ""), lista, estado,
        fecha_existe=fecha_existe, fluxo=fluxo,
    )
    if nivel == "feature":
        titulo += _conferir_regras(nome_alvo, conteudo)
    return titulo + apontamentos, CHAVE_DISCOVERY, lista.get("rev"), avisos


def verificar_card(
    alvo: str = "-",
    texto: str | None = None,
    raiz: Path | str | None = None,
    *,
    fluxo: str | None = None,
) -> list[Apontamento]:
    """Compatibilidade: so os apontamentos de verificar_card_regua."""
    return verificar_card_regua(alvo=alvo, texto=texto, raiz=raiz, fluxo=fluxo)[0]
