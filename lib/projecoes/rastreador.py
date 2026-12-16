"""Compilador das projeções do rastreador (`rastreador.json` e `mapa-capacidades.json`).

Lê e valida os arquivos de fluxo em `registro/fluxos/*.yaml` com leitor YAML estrito
(recusando chaves duplicadas) contra `registro/esquemas/fluxos-rastreador.schema.json`,
cobra a lista fechada de 15 predicados e os ganchos nomeados (regra 2026.4857.r1),
verifica boa formação do grafo (estágio inicial, finais e alcance sem nós soltos),
agrega classes e moldes vigentes do catálogo oficial e materializa `mapa-capacidades.json`
no contrato consumido pelo serviço `rastreador-api` (regra 2026.4857.r2).
"""
from __future__ import annotations

import hashlib
import json
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from .desfechos import _CarregadorYamlEstrito, _validar_no

VERSAO_FORMATO_RASTREADOR: int = 1
CAMINHO_ESQUEMA_FLUXOS = Path("registro/esquemas/fluxos-rastreador.schema.json")
CAMINHO_PASTA_FLUXOS = Path("registro/fluxos")

PREDICADOS_FECHADOS: frozenset[str] = frozenset(
    {
        "secoes_obrigatorias_do_estagio",
        "plano_de_story_completo",
        "tem_comentario_tipo",
        "inventario_fechado",
        "inventario_entregavel",
        "sem_filhas_abertas",
        "sem_comentarios_abertos",
        "sem_insumos_em_escrita",
        "exige_decisao_vinculada",
        "pai_em_estado_minimo",
        "exige_motivo",
        "sign_offs_respondidos",
        "campos_preenchidos",
        "aceite_verificado",
        "tem_filhas_ou_documentos",
    }
)

GANCHOS_FECHADOS: frozenset[str] = frozenset(
    {
        "despachar_balde_pequena_entrega",
        "retratar_balde_pequena_entrega",
        "fechar_incidente_dora",
        "parar_filhas_em_andamento",
        "retomar_filhas_paradas",
        "encerrar_filhas_em_cascata",
    }
)

NOTAS_TRANSVERSAIS: dict[str, str] = {
    "gatilhos": "Realiza passagens disparadas em todo fluxo de valor e ciclo.",
    "julgamentos": "Realiza passagens decididas por condição ou resultado em todo fluxo de valor e ciclo.",
}

_ORDEM_TIPO_CAMINHO: Mapping[str, int] = {
    "fluxo-nuclear": 0,
    "fluxo-auxiliar": 1,
    "ciclo": 2,
}
_DATA_TAMANHO = 10


class ErroCompilacaoRastreador(RuntimeError):
    """Recusa fechada na compilação dos fluxos ou do mapa do rastreador."""

    def __init__(self, erros: Sequence[str]) -> None:
        self.erros = tuple(erros)
        super().__init__("; ".join(self.erros))


def _digest_canonico(dados: Any) -> str:
    serializado = json.dumps(dados, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serializado.encode("utf-8")).hexdigest()


def _carregar_esquema_fluxos(arvore_harness: Path) -> dict[str, Any]:
    caminho = arvore_harness / CAMINHO_ESQUEMA_FLUXOS
    rel = CAMINHO_ESQUEMA_FLUXOS.as_posix()
    if not caminho.is_file():
        raise ErroCompilacaoRastreador([f"{rel}: esquema ausente"])
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroCompilacaoRastreador([f"{rel}: esquema JSON inválido: {exc}"]) from exc
    if not isinstance(dados, dict):
        raise ErroCompilacaoRastreador([f"{rel}: raiz do esquema deve ser objeto"])
    return dados


def _carregar_yaml_fluxo(caminho: Path, rel: str) -> dict[str, Any]:
    try:
        bruto = yaml.load(caminho.read_text(encoding="utf-8"), Loader=_CarregadorYamlEstrito)  # noqa: S506
    except (OSError, yaml.YAMLError) as exc:
        raise ErroCompilacaoRastreador([f"{rel}: YAML inválido: {exc}"]) from exc
    if not isinstance(bruto, dict):
        raise ErroCompilacaoRastreador([f"{rel}: raiz do fluxo deve ser mapeamento YAML"])
    return bruto


def _checar_condicoes_e_ganchos(rel: str, fluxo_id: str, doc: Mapping[str, Any]) -> list[str]:
    """Emite recusas explícitas nomeando o fluxo e a condição ou gancho fora da lista fechada."""
    erros: list[str] = []
    passagens = doc.get("passagens")
    if isinstance(passagens, list):
        for idx, passg in enumerate(passagens):
            if not isinstance(passg, Mapping):
                continue
            de = passg.get("de", "?")
            para = passg.get("para", "?")
            condicoes = passg.get("condicoes")
            if isinstance(condicoes, list):
                for cond in condicoes:
                    if not isinstance(cond, Mapping):
                        continue
                    pred = cond.get("predicado")
                    if isinstance(pred, str) and pred not in PREDICADOS_FECHADOS:
                        erros.append(
                            f"fluxo '{fluxo_id}' ({rel}, passagem #{idx} {de}->{para}): "
                            f"condição '{pred}' fora da lista fechada de predicados"
                        )
            ganchos_p = passg.get("ganchos")
            if isinstance(ganchos_p, list):
                for gancho in ganchos_p:
                    if isinstance(gancho, str) and gancho not in GANCHOS_FECHADOS:
                        erros.append(
                            f"fluxo '{fluxo_id}' ({rel}, passagem #{idx} {de}->{para}): "
                            f"gancho '{gancho}' fora da lista fechada"
                        )
    ganchos_top = doc.get("ganchos")
    if isinstance(ganchos_top, list):
        for gancho in ganchos_top:
            if isinstance(gancho, str) and gancho not in GANCHOS_FECHADOS:
                erros.append(f"fluxo '{fluxo_id}' ({rel}): gancho '{gancho}' fora da lista fechada")
    return erros


def _coletar_mapa_estagios(
    rel: str,
    fluxo_id: str,
    estagios: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Mapping[str, Any]], list[str]]:
    mapa: dict[str, Mapping[str, Any]] = {}
    erros: list[str] = []
    for est in estagios:
        est_id = str(est.get("id") or "").strip()
        if not est_id:
            continue
        if est_id in mapa:
            erros.append(f"fluxo '{fluxo_id}' ({rel}): estágio duplicado '{est_id}'")
        else:
            mapa[est_id] = est
    return mapa, erros


def _checar_iniciais_e_finais(
    rel: str,
    fluxo_id: str,
    doc: Mapping[str, Any],
    estagios_por_id: Mapping[str, Mapping[str, Any]],
) -> tuple[set[str], set[str], list[str]]:
    erros: list[str] = []
    inicial = str(doc.get("estagio_inicial") or "").strip()
    iniciais: set[str] = set()
    if inicial not in estagios_por_id:
        erros.append(
            f"fluxo '{fluxo_id}' ({rel}): estagio_inicial '{inicial}' não existe em estagios"
        )
    else:
        est_ini = estagios_por_id[inicial]
        if est_ini.get("retirado"):
            erros.append(f"fluxo '{fluxo_id}' ({rel}): estagio_inicial '{inicial}' está retirado")
        if est_ini.get("final"):
            erros.append(f"fluxo '{fluxo_id}' ({rel}): estagio_inicial '{inicial}' não pode ser final")
        iniciais.add(inicial)

    for extra in doc.get("estagios_iniciais_extras") or ():
        extra_id = str(extra).strip()
        if extra_id not in estagios_por_id:
            erros.append(
                f"fluxo '{fluxo_id}' ({rel}): estagio inicial extra '{extra_id}' não existe em estagios"
            )
        elif estagios_por_id[extra_id].get("retirado"):
            erros.append(
                f"fluxo '{fluxo_id}' ({rel}): estagio inicial extra '{extra_id}' está retirado"
            )
        else:
            iniciais.add(extra_id)

    finais = {
        eid
        for eid, est in estagios_por_id.items()
        if bool(est.get("final")) and not bool(est.get("retirado"))
    }
    if not finais:
        erros.append(f"fluxo '{fluxo_id}' ({rel}): fluxo deve declarar ao menos um estágio final ativo")
    return iniciais, finais, erros


def _checar_referencias_grafo(
    rel: str,
    fluxo_id: str,
    doc: Mapping[str, Any],
    estagios_por_id: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, set[str]], dict[str, set[str]], list[str]]:
    erros: list[str] = []
    adj: dict[str, set[str]] = {eid: set() for eid in estagios_por_id}
    rev: dict[str, set[str]] = {eid: set() for eid in estagios_por_id}

    for idx, passg in enumerate(doc.get("passagens") or ()):
        de = str(passg.get("de") or "").strip()
        para = str(passg.get("para") or "").strip()
        if de not in estagios_por_id:
            erros.append(
                f"fluxo '{fluxo_id}' ({rel}, passagem #{idx} {de}->{para}): estágio de origem '{de}' inexistente"
            )
        if para not in estagios_por_id:
            erros.append(
                f"fluxo '{fluxo_id}' ({rel}, passagem #{idx} {de}->{para}): estágio de destino '{para}' inexistente"
            )
        elif estagios_por_id[para].get("retirado"):
            erros.append(
                f"fluxo '{fluxo_id}' ({rel}, passagem #{idx} {de}->{para}): destino '{para}' está retirado"
            )
        if de in estagios_por_id and para in estagios_por_id:
            adj[de].add(para)
            rev[para].add(de)

    for eid, est in estagios_por_id.items():
        for saida in est.get("saidas_dono") or ():
            dest = str(saida.get("destino") or "").strip()
            if dest not in estagios_por_id:
                erros.append(
                    f"fluxo '{fluxo_id}' ({rel}, estágio '{eid}'): saida_dono aponta estágio inexistente '{dest}'"
                )

    for secao in doc.get("secoes") or ():
        chave_s = str(secao.get("chave") or "?")
        for est_ref in secao.get("obrigatoria_em") or ():
            if est_ref not in estagios_por_id:
                erros.append(
                    f"fluxo '{fluxo_id}' ({rel}, seção '{chave_s}'): obrigatoria_em aponta estágio inexistente '{est_ref}'"
                )

    return adj, rev, erros


def _bfs(origens: set[str], grafo: Mapping[str, set[str]]) -> set[str]:
    visitados = set(origens)
    fila = deque(origens)
    while fila:
        atual = fila.popleft()
        for prox in grafo.get(atual, ()):
            if prox not in visitados:
                visitados.add(prox)
                fila.append(prox)
    return visitados


def _validar_integridade_fluxo(rel: str, doc: Mapping[str, Any]) -> list[str]:
    fluxo_id = str(doc.get("identificador") or Path(rel).stem).strip()
    estagios_raw = doc.get("estagios") or ()
    estagios_por_id, erros = _coletar_mapa_estagios(rel, fluxo_id, estagios_raw)
    iniciais, finais, erros_if = _checar_iniciais_e_finais(rel, fluxo_id, doc, estagios_por_id)
    erros.extend(erros_if)
    adj, rev, erros_ref = _checar_referencias_grafo(rel, fluxo_id, doc, estagios_por_id)
    erros.extend(erros_ref)
    if erros:
        return erros

    ativos = {eid for eid, est in estagios_por_id.items() if not est.get("retirado")}
    alcancaveis = _bfs(iniciais, adj)
    inalcancaveis = sorted(ativos - alcancaveis)
    if inalcancaveis:
        erros.append(
            f"fluxo '{fluxo_id}' ({rel}): estágio(s) desconexo(s) ou inalcançável(is) "
            f"a partir da origem: {', '.join(inalcancaveis)}"
        )

    chegam_fim = _bfs(finais, rev)
    sem_saida = sorted(ativos - chegam_fim)
    if sem_saida:
        erros.append(
            f"fluxo '{fluxo_id}' ({rel}): estágio(s) sem caminho até estágio final: "
            f"{', '.join(sem_saida)}"
        )
    return erros


def _compilar_fluxos(arvore_harness: Path) -> dict[str, dict[str, Any]]:
    esquema = _carregar_esquema_fluxos(arvore_harness)
    pasta = arvore_harness / CAMINHO_PASTA_FLUXOS
    if not pasta.is_dir():
        raise ErroCompilacaoRastreador([f"{CAMINHO_PASTA_FLUXOS.as_posix()}: pasta ausente"])
    arquivos = sorted(pasta.glob("*.yaml"))
    if not arquivos:
        raise ErroCompilacaoRastreador([f"{CAMINHO_PASTA_FLUXOS.as_posix()}: nenhum fluxo *.yaml encontrado"])

    erros: list[str] = []
    fluxos: dict[str, dict[str, Any]] = {}
    for arq in arquivos:
        rel = arq.relative_to(arvore_harness).as_posix()
        try:
            doc = _carregar_yaml_fluxo(arq, rel)
        except ErroCompilacaoRastreador as exc:
            erros.extend(exc.erros)
            continue
        fluxo_id = str(doc.get("identificador") or arq.stem).strip()
        erros_sem = _checar_condicoes_e_ganchos(rel, fluxo_id, doc)
        erros_esq = _validar_no(rel, doc, esquema, esquema)
        if erros_sem:
            erros.extend(erros_sem)
        if erros_esq:
            erros.extend(e for e in erros_esq if not (erros_sem and "/predicado" in e))
            continue
        if erros_sem:
            continue
        erros_grafo = _validar_integridade_fluxo(rel, doc)
        if erros_grafo:
            erros.extend(erros_grafo)
            continue
        if fluxo_id in fluxos:
            erros.append(f"{rel}: identificador de fluxo duplicado '{fluxo_id}'")
            continue
        normalizado = dict(doc)
        normalizado["arquivo"] = rel
        normalizado["digest"] = _digest_canonico(doc)
        fluxos[fluxo_id] = normalizado

    if erros:
        raise ErroCompilacaoRastreador(erros)
    return dict(sorted(fluxos.items()))


def _slug_ficha(ficha: Mapping[str, Any], prefixo: str) -> str:
    slug = str(ficha.get("slug") or "").strip()
    if slug:
        return slug.removeprefix(f"{prefixo}:")
    chave = str(ficha.get("chave") or "").strip()
    if chave:
        return chave.removeprefix(f"{prefixo}:")
    return ""


def _primeiro(ficha: Mapping[str, Any], *nomes: str, padrao: Any = None) -> Any:
    fontes: list[Mapping[str, Any]] = [ficha]
    for sub in ("dados", "propriedades"):
        bloco = ficha.get(sub)
        if isinstance(bloco, Mapping):
            fontes.append(bloco)
    for fonte in fontes:
        for nome in nomes:
            if nome in fonte and fonte[nome] is not None:
                return fonte[nome]
    return padrao


def _escalar(valor: Any, padrao: Any = None) -> Any:
    if isinstance(valor, list):
        return valor[0] if valor else padrao
    return padrao if valor is None else valor


def _alvos(ficha: Mapping[str, Any], nome_ligacao: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    if not isinstance(ligs, Mapping):
        return []
    bruto = ligs.get(nome_ligacao)
    if bruto is None and isinstance(ligs.get("saida"), Mapping):
        bruto = ligs["saida"].get(nome_ligacao)
    if bruto is None:
        return []
    lista = bruto if isinstance(bruto, list) else [bruto]
    saida: list[str] = []
    for item in lista:
        if isinstance(item, str) and item.strip():
            saida.append(item.strip())
        elif isinstance(item, Mapping):
            alvo = str(item.get("alvo") or item.get("chave") or "").strip()
            if alvo:
                saida.append(alvo)
    return saida


def _extrair_classes_e_moldes(
    fichas_shape: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    classes: list[dict[str, Any]] = []
    moldes: dict[str, list[dict[str, Any]]] = {}
    for ficha in fichas_shape:
        slug = _slug_ficha(ficha, "shape")
        if not slug:
            continue
        rotulo = str(_escalar(_primeiro(ficha, "rotulo", padrao=slug), slug) or slug).strip()
        instanciavel = bool(_escalar(_primeiro(ficha, "instanciavel", padrao=True), True))
        categoria = str(_escalar(_primeiro(ficha, "categoria", padrao=""), "") or "").strip()
        estrato = str(_escalar(_primeiro(ficha, "estrato", padrao=""), "") or "").strip()
        mae_raw = _escalar(_primeiro(ficha, "mae", padrao=None), None)
        mae = str(mae_raw).removeprefix("shape:").strip() if isinstance(mae_raw, str) and mae_raw.strip() else None
        classes.append(
            {
                "slug": slug,
                "rotulo": rotulo,
                "instanciavel": instanciavel,
                "categoria": categoria,
                "estrato": estrato,
                "mae": mae,
            }
        )
        restricoes = ficha.get("restricoes")
        if isinstance(restricoes, list):
            secoes_shape: list[dict[str, Any]] = []
            for rest in restricoes:
                if not isinstance(rest, Mapping) or rest.get("tipo_de_valor") != "secao":
                    continue
                prop = str(rest.get("propriedade") or "").strip()
                if not prop:
                    continue
                secoes_shape.append(
                    {
                        "propriedade": prop,
                        "rotulo": str(rest.get("rotulo") or prop).strip(),
                        "obrigatoria": int(rest.get("minimo") or 0) >= 1,
                        "escrita": str(rest.get("escrita") or "prosa").strip(),
                    }
                )
            if secoes_shape:
                moldes[slug] = secoes_shape
    classes.sort(key=lambda item: item["slug"])
    return classes, dict(sorted(moldes.items()))


def compilar_rastreador(
    arvore_harness: Path,
    fichas_shape: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Valida todos os fluxos em `registro/fluxos/*.yaml` e monta o corpo de `rastreador.json`."""
    fluxos = _compilar_fluxos(arvore_harness)
    classes_olaria, moldes_shapes = _extrair_classes_e_moldes(fichas_shape)
    padrao = "legado" if "legado" in fluxos else next(iter(fluxos))
    return {
        "predicados_fechados": sorted(PREDICADOS_FECHADOS),
        "ganchos_fechados": sorted(GANCHOS_FECHADOS),
        "fluxos_padrao_por_nivel": {
            "ideia": padrao,
            "epico": padrao,
            "feature": padrao,
            "story": padrao,
        },
        "fluxos": fluxos,
        "classes_olaria": classes_olaria,
        "moldes_shapes": moldes_shapes,
    }


def _normalizar_autoridade(valor: str) -> str:
    for prefixo in ("cadeira:", "persona:"):
        if valor.startswith(prefixo):
            return valor.removeprefix(prefixo).strip()
    return valor.strip()


def _extrair_capacidades_ligacao(alvos: Sequence[str]) -> list[str]:
    caps: set[str] = set()
    for alvo in alvos:
        if alvo.startswith("capacidade:"):
            slug = alvo.removeprefix("capacidade:").strip()
            if slug:
                caps.add(slug)
        elif ":" not in alvo and alvo.strip():
            caps.add(alvo.strip())
    return sorted(caps)


def _fornada_das_fichas(fichas: Sequence[Mapping[str, Any]], padrao: str) -> str:
    versoes = [str(f.get("versao") or "").strip() for f in fichas if str(f.get("versao") or "").strip()]
    return max(versoes) if versoes else padrao


def _compilar_caminhos_fluxo(
    fichas_fluxo: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, list[str]]]]:
    caminhos: list[dict[str, Any]] = []
    matriz: dict[str, dict[str, list[str]]] = {}
    for ficha in fichas_fluxo:
        slug = _slug_ficha(ficha, "fluxo-de-valor")
        if not slug:
            continue
        tipo_bruto = _escalar(_primeiro(ficha, "tipo-de-fluxo", "tipo_de_fluxo", padrao=None), None)
        if tipo_bruto == "auxiliar":
            tipo = "fluxo-auxiliar"
        elif tipo_bruto in (None, "", "nuclear"):
            tipo = "fluxo-nuclear"
        else:
            raise ErroCompilacaoRastreador(
                [f"fluxo-de-valor:{slug}: tipo-de-fluxo inválido {tipo_bruto!r}"]
            )
        rotulo_bruto = _escalar(_primeiro(ficha, "rotulo", padrao=None), None)
        rotulo = (
            str(rotulo_bruto).strip()
            if isinstance(rotulo_bruto, str) and rotulo_bruto.strip()
            else slug.replace("-", " ")
        )
        alvos_proc = _alvos(ficha, "processa")
        processa = alvos_proc[0].removeprefix("shape:").strip() or None if alvos_proc else None
        caminhos.append({"slug": slug, "rotulo": rotulo, "tipo": tipo, "processa": processa})
        matriz[slug] = {
            "usa": _extrair_capacidades_ligacao(_alvos(ficha, "usa")),
            "carece_de": _extrair_capacidades_ligacao(_alvos(ficha, "carece-de")),
        }
    return caminhos, matriz


def _compilar_caminhos_ciclo(
    fichas_ciclo: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, list[str]]]]:
    caminhos: list[dict[str, Any]] = []
    matriz: dict[str, dict[str, list[str]]] = {}
    for ficha in fichas_ciclo:
        slug = _slug_ficha(ficha, "ciclo")
        if not slug:
            continue
        rotulo_bruto = _escalar(_primeiro(ficha, "rotulo", padrao=None), None)
        rotulo = (
            str(rotulo_bruto).strip()
            if isinstance(rotulo_bruto, str) and rotulo_bruto.strip()
            else slug.replace("-", " ")
        )
        alvos_proc = _alvos(ficha, "processa")
        processa = alvos_proc[0].removeprefix("shape:").strip() or None if alvos_proc else None
        caminhos.append({"slug": slug, "rotulo": rotulo, "tipo": "ciclo", "processa": processa})
        matriz[slug] = {
            "usa": _extrair_capacidades_ligacao(_alvos(ficha, "usa")),
            "carece_de": _extrair_capacidades_ligacao(_alvos(ficha, "carece-de")),
        }
    return caminhos, matriz


def compilar_mapa_capacidades(
    fichas_capacidade: Sequence[Mapping[str, Any]],
    fichas_fluxo: Sequence[Mapping[str, Any]],
    fichas_ciclo: Sequence[Mapping[str, Any]],
    *,
    fornada: str,
    compilado_em: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compila o conteúdo de `mapa-capacidades.json` no contrato consumido pelo rastreador."""
    capacidades: list[dict[str, Any]] = []
    for ficha in fichas_capacidade:
        slug = _slug_ficha(ficha, "capacidade")
        if not slug:
            continue
        rotulo_bruto = _escalar(_primeiro(ficha, "rotulo", padrao=None), None)
        rotulo = (
            str(rotulo_bruto).strip()
            if isinstance(rotulo_bruto, str) and rotulo_bruto.strip()
            else slug.replace("-", " ")
        )
        alvos_aut = _alvos(ficha, "esta-sob-autoridade-de")
        autoridade = _normalizar_autoridade(alvos_aut[0]) if alvos_aut else ""
        dif = _escalar(_primeiro(ficha, "diferenciacao", padrao=None), None)
        alvos_pai = _alvos(ficha, "faz-parte-de")
        pai = alvos_pai[0].removeprefix("capacidade:").strip() or None if alvos_pai else None
        alvos_cuida = _alvos(ficha, "cuida-de")
        cuida_de = alvos_cuida[0].removeprefix("shape:").strip() or None if alvos_cuida else None
        capacidades.append(
            {
                "slug": slug,
                "rotulo": rotulo,
                "autoridade": autoridade,
                "diferenciacao": dif,
                "pai": pai,
                "cuida_de": cuida_de,
            }
        )
    capacidades.sort(key=lambda item: item["slug"])

    caminhos_f, matriz_f = _compilar_caminhos_fluxo(fichas_fluxo)
    caminhos_c, matriz_c = _compilar_caminhos_ciclo(fichas_ciclo)
    caminhos = sorted(
        [*caminhos_f, *caminhos_c],
        key=lambda item: (_ORDEM_TIPO_CAMINHO[item["tipo"]], item["slug"]),
    )
    matriz_bruta = {**matriz_f, **matriz_c}
    matriz = {c["slug"]: matriz_bruta[c["slug"]] for c in caminhos}
    fornadas = {
        "capacidade": _fornada_das_fichas(fichas_capacidade, fornada),
        "fluxo-de-valor": _fornada_das_fichas(fichas_fluxo, fornada),
        "ciclo": _fornada_das_fichas(fichas_ciclo, fornada),
    }
    lida_em = compilado_em[:_DATA_TAMANHO] if len(compilado_em) >= _DATA_TAMANHO else compilado_em
    conteudo = {
        "capacidades": capacidades,
        "caminhos": caminhos,
        "matriz": matriz,
        "notas_transversais": dict(NOTAS_TRANSVERSAIS),
    }
    extra_proc: dict[str, Any] = {
        "lida_em": lida_em,
        "fornadas": fornadas,
    }
    return conteudo, extra_proc
