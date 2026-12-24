"""arranque — verificacao de texto de arranque (CLAUDE.md), textos comuns e gatilhos da porta."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

from .resultado import Apontamento

PONTEIRO_ARRANQUE = "abertura/arranque.md"
_PERMANENTES_PORTA = frozenset({"busca", "expediente"})

SINAIS_ARRANQUE = (
    re.compile(r"monta[_-]sessao", re.I),
    re.compile(r"vasculh", re.I),
    re.compile(r"de onde sai a cadeira", re.I),
    re.compile(r"primeira a[cç][aã]o", re.I),
    re.compile(r"improvis\w* cadeira", re.I),
    re.compile(r"PF_CADEIRA.{0,30}export", re.I | re.S),
)

FORA_DA_REGUA = ("archi_base", "mdm_rh", "i-have-adhd")
INSTANCIA_EFEMERA = ("fitas",)

TEXTOS_COMUNS_ARRANQUE = ()
TEXTOS_CADEIRA_DEFAULT = (
    "AGENTS.md",
    "agente/CLAUDE.md",
)
PRIMITIVAS_PROVIDER_RE = re.compile(r"\b(ToolSearch|call_mcp_tool|tool_search)\b")
DEFAULT_SEM_SLUG_RE = re.compile(
    r'(?:Sem slug[^\n]*cadeira="([a-z0-9-]+)"|sem slug,\s*(?:abre\s+)?`([a-z0-9-]+)`)',
    re.I,
)


def _sh(args: list[str], cwd: Optional[str | Path] = None) -> tuple[int, str, str]:
    try:
        p = subprocess.run(args, cwd=str(cwd) if cwd else None, capture_output=True, text=True)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except Exception as e:
        return 1, "", str(e)


def julgar_arranque(texto: str) -> tuple[str, int]:
    """Retorna ('aponta' | 'copia' | 'sem-arranque', n_sinais)."""
    if PONTEIRO_ARRANQUE in texto:
        return "aponta", 0
    n = sum(1 for r in SINAIS_ARRANQUE if r.search(texto))
    return ("copia" if n >= 2 else "sem-arranque"), n


def achar_claude_mds(raiz: Path) -> list[Path]:
    achados = []
    if (raiz / "CLAUDE.md").is_file():
        achados.append(raiz / "CLAUDE.md")
    for sub in sorted(raiz.iterdir()):
        if sub.name.startswith(".") or sub.name in FORA_DA_REGUA or sub.name in INSTANCIA_EFEMERA:
            continue
        if sub.is_dir() and not sub.is_symlink():
            cand = sub / "CLAUDE.md"
            if cand.is_file():
                achados.append(cand)
            for subsub in sorted(sub.iterdir()):
                if subsub.is_dir() and not subsub.is_symlink() and not subsub.name.startswith("."):
                    cand2 = subsub / "CLAUDE.md"
                    if cand2.is_file():
                        achados.append(cand2)
    return achados


def verificar_texto_comum_sem_primitiva(caminho: Path, rel: str) -> list[Apontamento]:
    """Reprova texto comum a toda superficie que cite primitiva especifica de provider."""
    try:
        texto = caminho.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return [
            Apontamento(
                rel,
                1,
                f"nao consegui ler arquivo: {e}",
                "verificar permissoes de leitura",
                severidade="bloqueante",
            )
        ]

    achados: list[Apontamento] = []
    for num, linha in enumerate(texto.splitlines(), 1):
        for m in PRIMITIVAS_PROVIDER_RE.finditer(linha):
            achados.append(
                Apontamento(
                    rel,
                    num,
                    f"texto comum cita primitiva de provider ({m.group(1)})",
                    "mover a receita por provider para a tabela do AGENTS.md/agente/CLAUDE.md",
                    severidade="bloqueante",
                    id="PRIMITIVA_PROVIDER",
                )
            )
    return achados


def _importar_modulos_gatilho(raiz: Path) -> tuple[Any, Any]:
    # Prioriza a lib da própria árvore onde o lint roda (release vigente), evitando
    # shadowing por cópia local antiga de `raiz/lib`.
    for cand in (raiz / "lib", Path(__file__).resolve().parents[2] / "lib"):
        if cand.is_dir():
            caminho = str(cand)
            if caminho in sys.path:
                sys.path.remove(caminho)
            sys.path.insert(0, caminho)
    import registro_porta
    from projecoes import compilador

    return registro_porta, compilador


def _carregar_fichas_leitor(compilador: Any, classe: str) -> list[dict[str, Any]]:
    leitor = compilador._abrir_cliente_leitor()
    ctx = compilador._contexto_compilador()
    _versao, fichas = compilador._ler_classe_pelo_leitor(leitor, ctx, classe)
    return fichas


def _resolver_destino_porta(
    chave: str,
    verbo_por_gatilho: Mapping[str, str],
    verbos_reg: Mapping[str, Any],
    compilador: Any,
) -> tuple[str | None, Apontamento | None]:
    verbo_slug = verbo_por_gatilho.get(chave)
    if verbo_slug is None:
        return None, Apontamento(
            chave,
            1,
            f"{chave}: nenhuma ficha recepcao:* expoe este gatilho tool-na-porta com um verbo",
            f"ligar uma recepcao:<slug> por expoe a {chave} e ao verbo, ou retirar o gatilho da porta",
            severidade="bloqueante",
            id="GATILHO_SEM_DESTINO",
        )
    if verbo_slug not in compilador.VERBOS_COM_GATILHO or verbo_slug not in verbos_reg:
        return None, Apontamento(
            chave,
            1,
            f"{chave}: destino de porta invalido ou ausente ({verbo_slug!r})",
            "apontar apenas um dos nove verbos com gatilho presentes em registro/porta.yaml",
            severidade="bloqueante",
            id="GATILHO_SEM_DESTINO",
        )
    return verbo_slug, None


def _auditar_fichas_gatilho(
    fichas_gatilho: Sequence[Mapping[str, Any]],
    verbo_por_gatilho: Mapping[str, str],
    verbos_reg: Mapping[str, Any],
    compilador: Any,
) -> tuple[
    list[Apontamento],
    dict[str, tuple[str, str, bool]],
    dict[str, tuple[str, str, bool]],
    set[str],
]:
    apontamentos: list[Apontamento] = []
    esperados_verbos: dict[str, tuple[str, str, bool]] = {}
    esperados_skills: dict[str, tuple[str, str, bool]] = {}
    permanentes: set[str] = set()
    teto = compilador.TETO_GATILHO_CHARS

    for ficha in fichas_gatilho:
        slug = compilador._slug_da_ficha(ficha, "gatilho")
        if not slug:
            continue
        chave = str(ficha.get("chave") or f"gatilho:{slug}").strip()
        texto = compilador._escalar(compilador._primeiro_campo(ficha, "texto", padrao=None), None)
        via_raw = compilador._escalar(compilador._primeiro_campo(ficha, "via", padrao=""), "")
        via = via_raw.strip() if isinstance(via_raw, str) else ""
        perm = compilador._escalar(compilador._primeiro_campo(ficha, "permanente", padrao=False), False)

        if not isinstance(texto, str) or not texto.strip():
            apontamentos.append(
                Apontamento(
                    chave,
                    1,
                    f"{chave}: campo canonico texto ausente ou vazio",
                    f"preencher dados.texto em {chave}",
                    severidade="bloqueante",
                    id="GATILHO_DIVERGENTE",
                )
            )
            continue
        if len(texto) > teto:
            apontamentos.append(
                Apontamento(
                    chave,
                    1,
                    f"{chave}: texto com {len(texto)} caracteres excede o teto de {teto}",
                    f"reduzir dados.texto em {chave} para ate {teto} caracteres",
                    severidade="bloqueante",
                    id="GATILHO_TETO",
                )
            )

        if via == "tool-na-porta":
            verbo_slug, erro = _resolver_destino_porta(chave, verbo_por_gatilho, verbos_reg, compilador)
            if erro is not None:
                apontamentos.append(erro)
                continue
            assert verbo_slug is not None
            esperados_verbos[verbo_slug] = (chave, texto, bool(perm))
            if perm is True:
                permanentes.add(verbo_slug)
        elif via == "skill-no-harness":
            esperados_skills[slug] = (chave, texto, bool(perm))
            if perm is True:
                permanentes.add(slug)

    return apontamentos, esperados_verbos, esperados_skills, permanentes


def _auditar_gatilhos_json(
    arq: Path,
    esperados_verbos: Mapping[str, tuple[str, str, bool]],
    esperados_skills: Mapping[str, tuple[str, str, bool]],
    permitidos: frozenset[str],
) -> list[Apontamento]:
    apontamentos: list[Apontamento] = []
    rel = "projecoes/gatilhos.json"
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [
            Apontamento(
                rel,
                1,
                f"gatilhos.json ilegivel em {arq}: {exc}",
                "recompilar projecoes do harness",
                severidade="bloqueante",
                id="GATILHO_DIVERGENTE",
            )
        ]

    bloco = dados.get("gatilhos") if isinstance(dados, Mapping) and isinstance(dados.get("gatilhos"), Mapping) else dados
    verbos_gj = bloco.get("verbos") if isinstance(bloco, Mapping) else {}
    skills_gj = bloco.get("skills") if isinstance(bloco, Mapping) else {}
    if not isinstance(verbos_gj, Mapping) or not isinstance(skills_gj, Mapping):
        return [
            Apontamento(
                rel,
                1,
                f"gatilhos.json sem mapas verbos/skills em {arq}",
                "recompilar projecoes do harness",
                severidade="bloqueante",
                id="GATILHO_DIVERGENTE",
            )
        ]

    for slug in sorted(verbos_gj):
        if slug not in permitidos:
            apontamentos.append(
                Apontamento(
                    rel,
                    1,
                    f"gatilhos.json expoe verbo fora dos nove permitidos: {slug!r}",
                    "remover gatilho sem destino e recompilar projecoes",
                    severidade="bloqueante",
                    id="GATILHO_SEM_DESTINO",
                )
            )

    for slug, (chave, texto, perm) in sorted(esperados_verbos.items()):
        item = verbos_gj.get(slug)
        if not isinstance(item, Mapping) or item.get("texto") != texto:
            apontamentos.append(
                Apontamento(
                    rel,
                    1,
                    f"{chave}: texto em gatilhos.json diverge literalmente da ficha",
                    "recompilar gatilhos.json a partir das fichas gatilho:*",
                    severidade="bloqueante",
                    id="GATILHO_DIVERGENTE",
                )
            )
        elif bool(item.get("permanente", False)) != perm:
            apontamentos.append(
                Apontamento(
                    rel,
                    1,
                    f"{chave}: marca permanente em gatilhos.json diverge da ficha",
                    "recompilar gatilhos.json com permanente fiel a ficha",
                    severidade="bloqueante",
                    id="GATILHO_CARGA_IMEDIATA",
                )
            )

    for slug, (chave, texto, _perm) in sorted(esperados_skills.items()):
        item = skills_gj.get(slug)
        if not isinstance(item, Mapping) or item.get("texto") != texto:
            apontamentos.append(
                Apontamento(
                    rel,
                    1,
                    f"{chave}: texto de skill em gatilhos.json diverge literalmente da ficha",
                    "recompilar gatilhos.json a partir das fichas gatilho:*",
                    severidade="bloqueante",
                    id="GATILHO_DIVERGENTE",
                )
            )

    return apontamentos


def _auditar_porta_json(
    arq: Path,
    esperados_verbos: Mapping[str, tuple[str, str, bool]],
) -> list[Apontamento]:
    apontamentos: list[Apontamento] = []
    rel = "projecoes/porta.json"
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [
            Apontamento(
                rel,
                1,
                f"porta.json ilegivel em {arq}: {exc}",
                "recompilar projecoes do harness",
                severidade="bloqueante",
                id="GATILHO_DIVERGENTE",
            )
        ]

    verbos_pj = dados.get("verbos") if isinstance(dados, Mapping) else None
    if not isinstance(verbos_pj, Mapping):
        return [
            Apontamento(
                rel,
                1,
                f"porta.json sem mapa verbos em {arq}",
                "recompilar projecoes do harness",
                severidade="bloqueante",
                id="GATILHO_DIVERGENTE",
            )
        ]

    marcadas_pj = {
        slug
        for slug, cfg in verbos_pj.items()
        if isinstance(cfg, Mapping) and cfg.get("sempre_carregada") is True
    }
    if marcadas_pj != _PERMANENTES_PORTA:
        apontamentos.append(
            Apontamento(
                rel,
                1,
                f"carga imediata em porta.json ({sorted(marcadas_pj)}) difere de {sorted(_PERMANENTES_PORTA)}",
                "manter sempre_carregada: true apenas em busca e expediente",
                severidade="bloqueante",
                id="GATILHO_CARGA_IMEDIATA",
            )
        )

    for slug, (chave, texto, perm) in sorted(esperados_verbos.items()):
        cfg = verbos_pj.get(slug)
        if not isinstance(cfg, Mapping) or cfg.get("descricao") != texto:
            apontamentos.append(
                Apontamento(
                    rel,
                    1,
                    f"{chave}: descricao em porta.json diverge literalmente da ficha",
                    "recompilar porta.json a partir das fichas gatilho:*",
                    severidade="bloqueante",
                    id="GATILHO_DIVERGENTE",
                )
            )
        elif bool(cfg.get("sempre_carregada", False)) != perm:
            apontamentos.append(
                Apontamento(
                    rel,
                    1,
                    f"{chave}: sempre_carregada em porta.json diverge da ficha",
                    "recompilar porta.json com sempre_carregada igual a permanente",
                    severidade="bloqueante",
                    id="GATILHO_CARGA_IMEDIATA",
                )
            )

    return apontamentos


def _obter_fichas_gatilho(
    fichas_gatilho: Sequence[Mapping[str, Any]] | None,
    compilador: Any,
) -> tuple[list[Mapping[str, Any]], Apontamento | None]:
    if fichas_gatilho is None:
        try:
            fichas: list[Mapping[str, Any]] = list(_carregar_fichas_leitor(compilador, "gatilho"))
        except Exception as exc:  # noqa: BLE001
            return [], Apontamento(
                "registro/porta.yaml",
                1,
                f"leitor unico indisponivel para conferir fichas gatilho:*: {exc}",
                "restabelecer o leitor unico antes de rodar lint arranque",
                severidade="bloqueante",
                id="GATILHO_FONTE_INDISPONIVEL",
            )
    else:
        fichas = list(fichas_gatilho)
    if not fichas:
        return [], Apontamento(
            "registro/porta.yaml",
            1,
            "nenhuma ficha gatilho:* encontrada para conferir o manifesto",
            "garantir as fichas gatilho:* no fichario",
            severidade="bloqueante",
            id="GATILHO_FONTE_INDISPONIVEL",
        )
    return fichas, None


def _obter_verbo_por_gatilho(
    fichas_recepcao: Sequence[Mapping[str, Any]] | None,
    compilador: Any,
) -> tuple[dict[str, str], Apontamento | None]:
    if fichas_recepcao is None:
        try:
            fichas_recepcao = _carregar_fichas_leitor(compilador, "recepcao")
        except Exception as exc:  # noqa: BLE001
            return {}, Apontamento(
                "registro/porta.yaml",
                1,
                f"leitor unico indisponivel para conferir fichas recepcao:*: {exc}",
                "restabelecer o leitor unico antes de rodar lint arranque",
                severidade="bloqueante",
                id="GATILHO_FONTE_INDISPONIVEL",
            )
    try:
        return compilador.mapear_verbos_por_gatilho(fichas_recepcao), None
    except compilador.ErroCompilacaoProjecao as exc:
        return {}, Apontamento(
            "registro/porta.yaml",
            1,
            str(exc),
            "ligar cada recepcao:<slug> por expoe a cada gatilho e ao verbo de mesmo nome",
            severidade="bloqueante",
            id="GATILHO_SEM_DESTINO",
        )


def _auditar_porta_yaml_contra_fichas(
    reg: Mapping[str, Any],
    registro_porta: Any,
    esperados_verbos: Mapping[str, tuple[str, str, bool]],
    permanentes: set[str],
    permitidos: frozenset[str],
) -> list[Apontamento]:
    apontamentos: list[Apontamento] = []
    verbos_reg = reg["verbos"]
    marcadas_yaml = registro_porta.sempre_carregadas(reg)
    if marcadas_yaml != _PERMANENTES_PORTA:
        apontamentos.append(
            Apontamento(
                "registro/porta.yaml",
                1,
                f"carga imediata em registro/porta.yaml ({sorted(marcadas_yaml)}) difere de {sorted(_PERMANENTES_PORTA)}",
                "manter sempre_carregada: true apenas em busca e expediente",
                severidade="bloqueante",
                id="GATILHO_CARGA_IMEDIATA",
            )
        )
    if permanentes != _PERMANENTES_PORTA:
        apontamentos.append(
            Apontamento(
                "registro/porta.yaml",
                1,
                f"fichas gatilho:* com permanente=true ({sorted(permanentes)}) diferem de {sorted(_PERMANENTES_PORTA)}",
                "manter permanente: true apenas em gatilho:busca e gatilho:expediente",
                severidade="bloqueante",
                id="GATILHO_CARGA_IMEDIATA",
            )
        )
    for slug in sorted(permitidos):
        if slug not in esperados_verbos:
            apontamentos.append(
                Apontamento(
                    "registro/porta.yaml",
                    1,
                    f"verbo {slug!r} sem ficha gatilho:* com via tool-na-porta",
                    f"gravar a ficha gatilho:{slug} e expo-la em recepcao:{slug} com verbo:{slug}",
                    severidade="bloqueante",
                    id="GATILHO_SEM_DESTINO",
                )
            )
            continue
        chave, texto_ficha, _perm = esperados_verbos[slug]
        desc_yaml = verbos_reg.get(slug, {}).get("descricao")
        if isinstance(desc_yaml, str) and desc_yaml.strip() and desc_yaml != texto_ficha:
            apontamentos.append(
                Apontamento(
                    "registro/porta.yaml",
                    1,
                    f"{chave}: descricao em registro/porta.yaml diverge literalmente da ficha",
                    f"alinhar verbos.{slug}.descricao ao campo texto de {chave}",
                    severidade="bloqueante",
                    id="GATILHO_DIVERGENTE",
                )
            )
    return apontamentos


def verificar_gatilhos_manifesto(
    raiz: Path | str,
    fichas_gatilho: Sequence[Mapping[str, Any]] | None = None,
    projecao_dir: Path | str | None = None,
    fichas_recepcao: Sequence[Mapping[str, Any]] | None = None,
) -> list[Apontamento]:
    """Audita igualdade literal, teto e carga imediata entre fichas gatilho:*, porta.yaml e projecoes."""
    raiz = Path(raiz)
    porta_yaml = raiz / "registro" / "porta.yaml"
    if not porta_yaml.is_file():
        return []

    registro_porta, compilador = _importar_modulos_gatilho(raiz)
    try:
        reg = registro_porta.carrega(porta_yaml)
    except registro_porta.RegistroIlegivel as exc:
        return [
            Apontamento(
                "registro/porta.yaml",
                1,
                f"registro/porta.yaml ilegivel: {exc}",
                "corrigir o formato de registro/porta.yaml",
                severidade="bloqueante",
                id="GATILHO_DIVERGENTE",
            )
        ]

    fichas, erro_fonte = _obter_fichas_gatilho(fichas_gatilho, compilador)
    if erro_fonte is not None:
        return [erro_fonte]
    verbo_por_gatilho, erro_recepcao = _obter_verbo_por_gatilho(fichas_recepcao, compilador)
    if erro_recepcao is not None:
        return [erro_recepcao]

    apontamentos, esperados_verbos, esperados_skills, permanentes = _auditar_fichas_gatilho(
        fichas,
        verbo_por_gatilho,
        reg["verbos"],
        compilador,
    )
    apontamentos.extend(
        _auditar_porta_yaml_contra_fichas(
            reg,
            registro_porta,
            esperados_verbos,
            permanentes,
            compilador.VERBOS_COM_GATILHO,
        )
    )

    pdir = Path(projecao_dir) if projecao_dir is not None else compilador.dir_current()
    gatilhos_json = pdir / "gatilhos.json"
    if gatilhos_json.is_file():
        apontamentos.extend(
            _auditar_gatilhos_json(
                gatilhos_json,
                esperados_verbos,
                esperados_skills,
                compilador.VERBOS_COM_GATILHO,
            )
        )
    porta_json = pdir / "porta.json"
    if porta_json.is_file():
        apontamentos.extend(_auditar_porta_json(porta_json, esperados_verbos))

    return apontamentos


def verificar_arranque(
    raiz: Path | str,
    staged: bool = False,
    alvo: Optional[str] = None,
) -> list[Apontamento]:
    """Verifica CLAUDE.md (ponteiro para abertura/arranque.md), textos comuns e gatilhos da porta."""
    raiz = Path(raiz)
    alvos: list[Path] = []
    comuns: list[tuple[Path, str]] = []
    checar_gatilhos = False
    rel_alvo = ""

    if staged:
        rc, saida, _ = _sh(["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"], cwd=raiz)
        if rc == 0 and saida:
            for n in saida.splitlines():
                rel_s = n.strip()
                caminho = raiz / rel_s
                if not caminho.is_file():
                    continue
                if rel_s.endswith("CLAUDE.md"):
                    alvos.append(caminho)
                elif rel_s in TEXTOS_COMUNS_ARRANQUE:
                    comuns.append((caminho, rel_s))
                elif rel_s == "registro/porta.yaml":
                    checar_gatilhos = True
    elif alvo:
        caminho = (raiz / alvo).resolve()
        if not caminho.is_file():
            return [
                Apontamento(
                    alvo,
                    1,
                    f"arquivo {alvo!r} nao encontrado",
                    "indicar caminho valido para CLAUDE.md",
                    severidade="bloqueante",
                )
            ]
        try:
            rel_alvo = str(caminho.relative_to(raiz.resolve()))
        except ValueError:
            rel_alvo = alvo
        if rel_alvo == "registro/porta.yaml":
            checar_gatilhos = True
        elif rel_alvo in TEXTOS_COMUNS_ARRANQUE:
            comuns.append((caminho, rel_alvo))
        elif rel_alvo not in TEXTOS_CADEIRA_DEFAULT or rel_alvo.endswith("CLAUDE.md"):
            alvos.append(caminho)
    else:
        alvos = achar_claude_mds(raiz)
        for rel_c in TEXTOS_COMUNS_ARRANQUE:
            cand = raiz / rel_c
            if cand.is_file():
                comuns.append((cand, rel_c))
        checar_gatilhos = (raiz / "registro" / "porta.yaml").is_file()

    apontamentos: list[Apontamento] = []
    for c in alvos:
        try:
            rel = str(c.relative_to(raiz))
        except ValueError:
            rel = c.name

        try:
            texto = c.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            apontamentos.append(
                Apontamento(
                    rel,
                    1,
                    f"nao consegui ler arquivo: {e}",
                    "verificar permissoes de leitura",
                    severidade="bloqueante",
                )
            )
            continue

        veredito, n = julgar_arranque(texto)
        if veredito == "copia":
            apontamentos.append(
                Apontamento(
                    rel,
                    1,
                    f"CLAUDE.md com bloco proprio de arranque sem apontador ({n} sinais)",
                    f"substituir o bloco pelo ponteiro para {PONTEIRO_ARRANQUE}",
                    severidade="bloqueante",
                    id="COPIA",
                )
            )

    for caminho_c, rel_c in comuns:
        apontamentos.extend(verificar_texto_comum_sem_primitiva(caminho_c, rel_c))

    abertura_dir = raiz / "abertura"
    vivas = {p.parent.name for p in abertura_dir.glob("*/persona.md") if p.is_file()} if abertura_dir.is_dir() else set()
    if vivas:
        for rel_d in TEXTOS_CADEIRA_DEFAULT:
            if alvo and rel_d != rel_alvo:
                continue
            cand_d = raiz / rel_d
            if not cand_d.is_file():
                continue
            try:
                txt_d = cand_d.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for num, linha in enumerate(txt_d.splitlines(), 1):
                for m in DEFAULT_SEM_SLUG_RE.finditer(linha):
                    slug = m.group(1) or m.group(2)
                    if slug and slug not in vivas:
                        apontamentos.append(
                            Apontamento(
                                rel_d,
                                num,
                                f"cadeira default sem slug ({slug!r}) nao existe em abertura/",
                                "usar slug de cadeira viva em abertura/<slug>/persona.md",
                                severidade="bloqueante",
                                id="CADEIRA_DEFAULT_INVALIDA",
                            )
                        )

    if checar_gatilhos:
        apontamentos.extend(verificar_gatilhos_manifesto(raiz))

    return apontamentos
