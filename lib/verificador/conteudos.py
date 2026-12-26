"""conteudos — passo 4 (colher): ponto único de leitura externa do verificador (card #4941).

Concentra toda leitura externa sob relógio monotônico único:
- `construcao`: leitor único (`ClienteLeitor`), Olaria (`FicharioBanco`) ou `conteudo_ensaio`
  em memória, sem varrer diretórios de bancada em produção;
- `producao`: sondas locais de host (`SondasHost`) + lado declarado, com descida tipada
  (`plataforma` → `implantacao` → `stack` → `servico`), trava de ciclo e teto de profundidade;
- `externo`: retrato datado via coletor injetado.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from busca.catalogo_db import (
    SQL_FICHA_INTEIRA,
    caminho_do_molde,
    ficha_da_chave,
    resolver as resolver_alvo_casa,
)
from cliente_io.leitor import (
    ClienteLeitor,
    ContextoChamada,
    ErroClienteLeitor,
    SeletorParte,
    sanitizar_recebido,
)
from cliente_io.recusa import Recusa
from cliente_io.retrato import Retrato

from .coleta_visual import colher_pacote_visual
from .sondas_host import AlvoSonda, SeletorSonda, SondasHost
from .tipos import (
    CHAVE_FIGURA_INLINE,
    CHAVE_PROSA_INLINE,
    CLASSE_FIGURA_INLINE,
    CLASSE_PROSA_INLINE,
    CLASSES_VISUAL,
    DENSIDADE_PADRAO_CASA,
    FORMAS_QUESITO,
    LINGUA_PADRAO_CASA,
    PREFIXOS_REGUA_ITENS,
    REGUA_CONFERIR_DIAGRAMAS,
    REGUA_CONFERIR_TELAS_PRODUCAO,
    REGUA_PROSA_REGISTRO,
    REGUAS_VISUAL_TELAS,
    SLUGS_GABARITO_PROSA_NOMINAIS,
    AlvoColhido,
    AlvoVerificado,
    AmbienteVerificacao,
    ErroVerificacaoParcial,
    LeitorFichario,
    PacoteVisualColhido,
    PedidoVerificacao,
    PlanoVerificacao,
    QuesitoResolvido,
    ReguaFicha,
    VereditoItem,
)

_REGRA_CONTEUDOS = "ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?"
_REGRA_PRODUCAO = "ato:verificar §Como o serviço se isola e opera na produção e no gancho git?"
_CLASSES_CODIGO = frozenset({"componente", "repositorio", "release"})
_RE_SHA = re.compile(r"^[0-9a-fA-F]{7,40}$")

TETO_PROFUNDIDADE_PARTES = 4
HIERARQUIA_PRODUCAO: Mapping[str, str] = {
    "plataforma": "implantacao",
    "implantacao": "stack",
    "stack": "servico",
}
_SQL_LINHAGEM_CLASSE = """
SELECT ancestral AS slug FROM casa_leitura.linhagem_das_classes WHERE classe = $1 ORDER BY nivel
"""
REGISTRO_PADRAO_GENERO: Mapping[str, tuple[str, str, str]] = {
    "verbete": ("entender", "desenvolvida", "especialista"),
    "travessia": ("entender", "corrente", "praticante"),
    "especificacao": ("conferir", "desenvolvida", "especialista"),
    "contrato": ("conferir", "corrente", "especialista"),
    "visao": ("entender", "desenvolvida", "especialista"),
    "proposta": ("escolher", "corrente", "praticante"),
    "pitch": ("escolher", "corrente", "leigo"),
    "diretriz": ("conferir", "corrente", "praticante"),
    "verificacao": ("fazer", "enxuta", "especialista"),
    "processo": ("fazer", "enxuta", "praticante"),
    "runbook": ("fazer", "corrente", "leigo"),
    "disposicao": ("entender", "enxuta", "praticante"),
    "relato": ("entender", "desenvolvida", "praticante"),
    "parecer": ("entender", "desenvolvida", "especialista"),
    "comparacao": ("escolher", "desenvolvida", "praticante"),
    "conciliacao": ("entender", "desenvolvida", "especialista"),
    "revisao": ("entender", "desenvolvida", "especialista"),
    "relint": ("entender", "corrente", "praticante"),
    "artigo": ("entender", "exaustiva", "especialista"),
    "explicacao": ("entender", "corrente", "praticante"),
    "deixa": ("fazer", "enxuta", "praticante"),
    "micropublicacao": ("entender", "enxuta", "praticante"),
    "tutorial": ("fazer", "corrente", "praticante"),
    "inventario": ("conferir", "desenvolvida", "praticante"),
    "diagnostico": ("entender", "desenvolvida", "praticante"),
    "medicao": ("conferir", "desenvolvida", "especialista"),
    "prova": ("entender", "desenvolvida", "praticante"),
    "benchmark": ("escolher", "desenvolvida", "praticante"),
    "panorama": ("entender", "desenvolvida", "praticante"),
    "estudo": ("entender", "desenvolvida", "praticante"),
    "revisao-de-literatura": ("entender", "desenvolvida", "especialista"),
    "fichamento": ("entender", "desenvolvida", "praticante"),
    "resenha": ("escolher", "desenvolvida", "praticante"),
    "extrato": ("conferir", "corrente", "praticante"),
    "ideacao": ("entender", "corrente", "praticante"),
    "sintese": ("entender", "desenvolvida", "especialista"),
    "revisao-critica": ("entender", "desenvolvida", "especialista"),
    "analise-de-risco": ("escolher", "desenvolvida", "praticante"),
    "pentest": ("conferir", "desenvolvida", "especialista"),
}

GABARITO_PARA_GENERO: Mapping[str, str] = {
    "gabarito:verbete-conceito": "verbete",
    "gabarito:comportamento": "disposicao",
    "gabarito:prosa-ambiente": "deixa",
    **{
        f"gabarito:prosa-{slug}": slug
        for slug in REGISTRO_PADRAO_GENERO
        if slug not in {"verbete", "disposicao", "deixa"}
    },
}

_SQL_COLUNAS_PROSA_SHAPE = (
    "SELECT column_name FROM information_schema.columns "
    "WHERE table_schema = 'casa' AND table_name = 'shape' "
    "AND column_name IN ('genero', 'genero_referencia', 'densidade')"
)

_ESTADOS_TERMINAIS_CARD = frozenset(
    {
        "entregue",
        "recusada",
        "cancelada",
        "encerrada",
        "resolvido",
        "resolvida",
        "descartada",
    }
)


def _sem_acento(texto: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFD", texto) if unicodedata.category(ch) != "Mn"
    )


def traduzir_recusa_retrato(exc: Recusa) -> Recusa:
    """Normaliza recusas internas do `Retrato` para a tabela de códigos do ato `verificar`."""
    if exc.codigo in ("conexoes-esgotadas", "banco-indisponivel"):
        return Recusa(
            3,
            "dependencia-sem-resposta",
            onde=exc.onde or "leitor",
            recebido=sanitizar_recebido(exc.recebido),
            regra=_REGRA_CONTEUDOS,
            cura=exc.cura or "o banco casa não respondeu ou atingiu o teto de conexões",
        )
    if exc.codigo == "prazo-estourado":
        return Recusa(
            5,
            "tempo-esgotado",
            onde=exc.onde or "leitor",
            recebido=sanitizar_recebido(exc.recebido),
            regra=_REGRA_CONTEUDOS,
            cura=exc.cura or "o prazo do retrato de leitura esgotou",
        )
    return exc


def _prazo_restante_ms(deadline: float, *, onde: str, recebido: str) -> int:
    restante_ms = int((deadline - time.monotonic()) * 1000)
    if restante_ms <= 0:
        raise Recusa(
            5,
            "tempo-esgotado",
            onde=onde,
            recebido=sanitizar_recebido(recebido),
            regra=_REGRA_CONTEUDOS,
            cura="o prazo monotônico externo da chamada esgotou durante a coleta do alvo",
        )
    return restante_ms


def _normalizar_nome_classe(ref: str) -> str:
    limpo = ref.strip()
    if limpo.startswith("shape:"):
        return limpo.removeprefix("shape:")
    return limpo


def _raiz_release_platafirma() -> Path:
    bruto = (
        os.environ.get("PF_RELEASE_RAIZ")
        or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    ).strip()
    return Path(bruto)


def _pasta_release_casa() -> Path:
    rel_env = (os.environ.get("PLATAFIRMA_RELEASE") or "").strip()
    candidatos = [
        *([Path(rel_env) / "casa"] if rel_env else []),
        _raiz_release_platafirma() / "current" / "casa",
        _raiz_release_platafirma() / "platafirma-casa" / "current",
    ]
    for pasta in candidatos:
        if pasta.is_dir():
            return pasta
    return candidatos[0]


def _ler_texto_release_casa(documento: str | None) -> tuple[Path | None, str | None]:
    if not documento:
        return None, None
    release_casa = _pasta_release_casa()
    caminho = release_casa / documento
    try:
        return release_casa, caminho.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return release_casa, None


def _achar_documento_ficha_na_casa(classe: str, slug: str, dados: Mapping[str, Any]) -> str | None:
    release_casa = _pasta_release_casa()
    goldens = dados.get("golden")
    if isinstance(goldens, list):
        for item in goldens:
            if isinstance(item, Mapping) and item.get("endereco"):
                end = str(item["endereco"]).strip()
                if (release_casa / end).is_file():
                    return end
    ref = dados.get("referencia")
    if isinstance(ref, Mapping) and ref.get("endereco"):
        end = str(ref["endereco"]).strip()
        if (release_casa / end).is_file():
            return end
    partes = slug.split(":")
    for prefixo in ("instancias", "referencias/instancias"):
        base = release_casa / prefixo / classe
        if not base.is_dir():
            continue
        direto = base / ("/".join(partes) + ".md")
        if direto.is_file():
            return direto.relative_to(release_casa).as_posix()
        if len(partes) == 1:
            casados = sorted(base.glob(f"{partes[0]}-*.md"))
            if casados:
                return casados[0].relative_to(release_casa).as_posix()
    return None


class FicharioBanco:
    """Adaptador de `LeitorFichario` sobre um único `Retrato` aberto para a chamada inteira."""

    def __init__(self, retrato: Retrato) -> None:
        self._retrato = retrato
        self._cache_ficha: dict[str, dict[str, Any] | None] = {}
        self._cache_linhagem: dict[str, tuple[str, ...]] = {}
        self._cache_prosa_shape: dict[str, tuple[str | None, str | None, str | None]] = {}
        self._colunas_prosa_shape: frozenset[str] | None = None

    def _ler_completa(self, chave: str) -> dict[str, Any] | None:
        if chave in self._cache_ficha:
            return self._cache_ficha[chave]
        try:
            f = ficha_da_chave(self._retrato, chave)
            if f is None:
                self._cache_ficha[chave] = None
                return None
            linhas = self._retrato.consultar(SQL_FICHA_INTEIRA, f.uuid)
        except Recusa as exc:
            raise traduzir_recusa_retrato(exc) from exc
        if not linhas or not isinstance(linhas[0].get("ficha"), Mapping):
            self._cache_ficha[chave] = None
            return None
        dados = dict(linhas[0]["ficha"])
        dados["_ficha_obj"] = f
        self._cache_ficha[chave] = dados
        return dados

    def ler_regua(self, chave: str) -> ReguaFicha | None:
        dados = self._ler_completa(chave)
        if dados is None:
            return None
        forma = str(dados.get("classe") or "").strip()
        if forma not in FORMAS_QUESITO:
            return None
        bruto_campos = dados.get("campos") or dados.get("dados")
        campos = bruto_campos if isinstance(bruto_campos, Mapping) else {}

        def _primeiro(val: object) -> str:
            if isinstance(val, list):
                return str(val[0]).strip() if val else ""
            return str(val).strip() if val is not None else ""

        ligs_saida = (
            dados.get("ligacoes", {}).get("saida", {})
            if isinstance(dados.get("ligacoes"), Mapping)
            else {}
        )
        trata_de = tuple(
            str(x)
            for x in (
                ligs_saida.get("trata-de")
                or ligs_saida.get("sobre")
                or ligs_saida.get("usa")
                or []
            )
            if str(x).strip()
        )
        apoia = ligs_saida.get("apoia-se-em") or ligs_saida.get("garantido-por") or []
        apoia_se_em = str(apoia[0]).strip() if apoia else None
        contra = _primeiro(campos.get("contra-o-que")) or "construcao"
        versao = (
            _primeiro(campos.get("rev"))
            or _primeiro(campos.get("versao"))
            or str(dados.get("fornada") or "1")
        )
        verifica_list = ligs_saida.get("verifica") or []
        verifica = str(verifica_list[0]).strip() if verifica_list else None
        return ReguaFicha(
            chave=str(dados.get("chave") or chave),
            forma=forma,
            sobre=trata_de,
            contra_o_que=contra,
            garantido_por=apoia_se_em,
            versao=versao,
            verifica=verifica,
        )

    def _linhagem(self, classe: str) -> tuple[str, ...]:
        cls = _normalizar_nome_classe(classe)
        if cls in self._cache_linhagem:
            return self._cache_linhagem[cls]
        try:
            linhas = self._retrato.consultar(_SQL_LINHAGEM_CLASSE, cls)
        except Recusa as exc:
            raise traduzir_recusa_retrato(exc) from exc
        cadeia = tuple(str(r["slug"]).strip() for r in linhas if r.get("slug")) or (cls,)
        self._cache_linhagem[cls] = cadeia
        return cadeia

    def reguas_padrao(self, classe: str) -> tuple[str, ...]:
        encontradas: list[str] = []
        vistos: set[str] = set()
        for anc in reversed(self._linhagem(classe)):
            dados = self._ler_completa(f"shape:{anc}")
            if dados is None:
                continue
            ligs_saida = (
                dados.get("ligacoes", {}).get("saida", {})
                if isinstance(dados.get("ligacoes"), Mapping)
                else {}
            )
            padroes = (
                ligs_saida.get("verifica-se-por")
                or ligs_saida.get("regua-padrao")
                or ligs_saida.get("verificado-por")
                or []
            )
            for item in padroes:
                chave = str(item).strip()
                if chave and chave not in vistos:
                    vistos.add(chave)
                    encontradas.append(chave)
        return tuple(encontradas)

    def reguas_candidatas(self, classe: str) -> tuple[str, ...]:
        encontradas: set[str] = set()
        for anc in self._linhagem(classe):
            dados = self._ler_completa(f"shape:{anc}")
            if dados is None:
                continue
            ligs_chegada = (
                dados.get("ligacoes", {}).get("chegada", {})
                if isinstance(dados.get("ligacoes"), Mapping)
                else {}
            )
            for item in ligs_chegada.get("trata-de") or ligs_chegada.get("sobre") or []:
                chave = str(item).strip()
                if chave:
                    encontradas.add(chave)
        return tuple(sorted(encontradas))

    def classes_do_nivel_card(self, nivel: str) -> tuple[str, ...]:
        """Stub compatível sem consulta às oito subclasses de card (regra 2026.4857.r10)."""
        _ = nivel
        return ()

    def ler_alvo(self, chave: str) -> AlvoVerificado | None:
        dados = self._ler_completa(chave)
        if dados is None:
            return None
        f_obj = dados["_ficha_obj"]
        decl = dados.get("declaracao") if isinstance(dados.get("declaracao"), Mapping) else {}
        molde = str(decl.get("molde") or "") if decl else ""
        documento: str | None = None
        slug = f_obj.chave.split(":", 1)[1] if ":" in f_obj.chave else f_obj.chave
        # O molde da classe aponta as instâncias dela; o documento da própria classe tem lugar fixo.
        ref_da_classe = f"referencias/classes/{slug}.md"
        if f_obj.classe == "shape" and (_pasta_release_casa() / ref_da_classe).is_file():
            documento = ref_da_classe
        elif molde:
            documento, _ = caminho_do_molde(molde, f_obj)
        else:
            shape_dados = self._ler_completa(f"shape:{f_obj.classe}")
            shape_decl = shape_dados.get("declaracao") if isinstance(shape_dados, Mapping) else None
            if isinstance(shape_decl, Mapping) and shape_decl.get("molde"):
                documento, _ = caminho_do_molde(str(shape_decl["molde"]), f_obj)

        if not documento:
            resolvido = resolver_alvo_casa(self._retrato, f_obj, _raiz_release_platafirma())
            if resolvido.documento and resolvido.caminho is not None and resolvido.caminho.is_file():
                documento = resolvido.documento
            else:
                documento = _achar_documento_ficha_na_casa(f_obj.classe, slug, dados)
        raiz_casa, texto = _ler_texto_release_casa(documento)
        versao = str(dados.get("fornada") or "vigente")
        return AlvoVerificado(
            chave=f_obj.chave_lida,
            classe=f_obj.classe,
            slug=slug,
            versao=versao,
            raiz=raiz_casa,
            caminho=documento,
            texto=texto,
        )

    def ler_prosa_shape(self, classe: str) -> tuple[str | None, str | None, str | None]:
        """Lê `(genero, genero_referencia, densidade)` da shape sem falhar se a coluna ainda não existe."""
        slug = _normalizar_nome_classe(classe)
        if not slug:
            return None, None, None
        if slug in self._cache_prosa_shape:
            return self._cache_prosa_shape[slug]
        try:
            if self._colunas_prosa_shape is None:
                cols = self._retrato.consultar(_SQL_COLUNAS_PROSA_SHAPE)
                self._colunas_prosa_shape = frozenset(
                    str(r.get("column_name") or "").strip() for r in cols if r.get("column_name")
                )
            presentes = [c for c in ("genero", "genero_referencia", "densidade") if c in self._colunas_prosa_shape]
            if not presentes:
                self._cache_prosa_shape[slug] = (None, None, None)
                return None, None, None
            sql_sel = f"SELECT {', '.join(presentes)} FROM casa.shape WHERE slug = $1 LIMIT 1"
            linhas = self._retrato.consultar(sql_sel, slug)
        except Recusa:
            return None, None, None
        if not linhas:
            self._cache_prosa_shape[slug] = (None, None, None)
            return None, None, None
        linha = linhas[0]
        res = (
            str(linha.get("genero")).strip() if linha.get("genero") else None,
            str(linha.get("genero_referencia")).strip() if linha.get("genero_referencia") else None,
            str(linha.get("densidade")).strip() if linha.get("densidade") else None,
        )
        self._cache_prosa_shape[slug] = res
        return res

    def linhagem_compativel(self, classe_alvo: str, sobre: Sequence[str]) -> bool:
        linhagem = set(self._linhagem(classe_alvo))
        return any(_normalizar_nome_classe(s) in linhagem for s in sobre)


def _colher_via_leitor_unico(
    pedido: PedidoVerificacao,
    chave: str,
    deadline: float,
    *,
    cliente_leitor: Any | None = None,
) -> tuple[str, dict[str, Any]]:
    restante_ms = _prazo_restante_ms(deadline, onde="leitor", recebido=chave)
    cliente = cliente_leitor if cliente_leitor is not None else ClienteLeitor()
    ctx_ped = pedido.contexto
    ctx = ContextoChamada(
        sujeito=ctx_ped.sujeito if ctx_ped is not None else "",
        sessao_id=ctx_ped.sessao_id if ctx_ped is not None else None,
        verbo=pedido.verbo,
        origem_autenticada="verificador",
        origem_declarada="verificador",
        prazo_ms=restante_ms,
    )
    try:
        resp = cliente.ler(ctx, [chave], seletor=SeletorParte(inteiro=True))
    except ErroClienteLeitor as exc:
        if exc.recusa.saida == 5:
            raise Recusa(
                5,
                "tempo-esgotado",
                onde="leitor",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_CONTEUDOS,
                cura=exc.recusa.cura,
            ) from exc
        if exc.recusa.saida == 4:
            raise exc.recusa from exc
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="leitor",
            recebido=sanitizar_recebido(chave),
            regra=_REGRA_CONTEUDOS,
            cura=exc.recusa.cura or f"leitor único indisponível ao colher '{chave}'",
        ) from exc

    resultados = resp.get("resultados") if isinstance(resp, Mapping) else None
    if isinstance(resultados, list) and resultados:
        primeiro = resultados[0]
        if isinstance(primeiro, Mapping) and primeiro.get("recusa"):
            rec = primeiro["recusa"]
            codigo = str(rec.get("codigo") or "alvo-inexistente")
            saida = 1 if "inexistente" in codigo else 3
            raise Recusa(
                saida,
                codigo,
                onde=str(rec.get("onde") or "leitor"),
                recebido=sanitizar_recebido(rec.get("recebido") or chave),
                regra=_REGRA_CONTEUDOS,
                cura=str(rec.get("cura") or f"falha ao ler '{chave}' no leitor único"),
            )
        if isinstance(primeiro, Mapping):
            versao = str(primeiro.get("versao") or primeiro.get("fornada") or "")
            if not versao:
                corpo_bytes = json.dumps(primeiro, ensure_ascii=False, sort_keys=True).encode("utf-8")
                versao = f"sha256:{hashlib.sha256(corpo_bytes).hexdigest()[:16]}"
            return versao, dict(primeiro)
    raise Recusa(
        1,
        "alvo-inexistente",
        onde="leitor",
        recebido=sanitizar_recebido(chave),
        regra=_REGRA_CONTEUDOS,
        cura=f"o alvo '{chave}' não foi encontrado pelo leitor único",
        proximo=f"busca ler {chave}",
    )


def descer_partes_producao(
    raiz_chave: str,
    obter_filhas: Callable[[str], Sequence[str]],
    *,
    profundidade_max: int = TETO_PROFUNDIDADE_PARTES,
    deadline: float | None = None,
    parciais: Sequence[VereditoItem] = (),
) -> tuple[str, ...]:
    """Percorre hierarquia tipada (`plataforma → implantacao → stack → servico`) com trava de ciclo e teto."""
    ordem: list[str] = []
    pilha_caminho: set[str] = set()
    visitados: set[str] = set()

    def _visitar(chave: str, profundidade: int) -> None:
        if deadline is not None and time.monotonic() >= deadline:
            rec = Recusa(
                5,
                "tempo-esgotado",
                onde="producao",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_PRODUCAO,
                cura="prazo esgotado durante a descida às partes em produção",
            )
            raise ErroVerificacaoParcial(rec, parciais)
        if chave in pilha_caminho:
            rec = Recusa(
                5,
                "ciclo-de-partes",
                onde="producao",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_PRODUCAO,
                cura=f"ciclo detectado na hierarquia de partes em '{chave}'",
            )
            raise ErroVerificacaoParcial(rec, parciais)
        if profundidade > profundidade_max:
            rec = Recusa(
                5,
                "profundidade-excedida",
                onde="producao",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_PRODUCAO,
                cura=f"profundidade máxima ({profundidade_max}) excedida ao descer em '{chave}'",
            )
            raise ErroVerificacaoParcial(rec, parciais)
        if chave in visitados:
            return
        pilha_caminho.add(chave)
        visitados.add(chave)
        ordem.append(chave)
        classe = chave.split(":", 1)[0].strip()
        esperada = HIERARQUIA_PRODUCAO.get(classe)
        if esperada is not None:
            for filha in obter_filhas(chave):
                filha_limpa = str(filha).strip()
                if not filha_limpa:
                    continue
                if filha_limpa.split(":", 1)[0].strip() == esperada:
                    _visitar(filha_limpa, profundidade + 1)
        pilha_caminho.remove(chave)

    _visitar(raiz_chave, 0)
    return tuple(ordem)


def colher_alvo(
    pedido: PedidoVerificacao,
    quesito: QuesitoResolvido,
    *,
    prazo_restante_ms: int,
    fichario: LeitorFichario | None = None,
    ambiente: AmbienteVerificacao | None = None,
) -> AlvoColhido:
    """Passo 4 único: colhe `AlvoColhido` sob relógio monotônico sem varrer bancada em produção."""
    amb = ambiente or AmbienteVerificacao()
    deadline = time.monotonic() + (max(1, int(prazo_restante_ms)) / 1000.0)
    chave = pedido.alvo
    classe = chave.split(":", 1)[0].strip()

    if pedido.conteudo_ensaio is not None:
        digest = hashlib.sha256(pedido.conteudo_ensaio).hexdigest()[:16]
        return AlvoColhido(
            chave_canonica=chave,
            classe=classe,
            plano=quesito.contra_o_que,
            retrato_colhido=f"ensaio:sha256:{digest}",
            dados={"bytes": pedido.conteudo_ensaio, "texto": pedido.conteudo_ensaio.decode("utf-8", errors="replace")},
        )

    if quesito.contra_o_que == "externo":
        restante = _prazo_restante_ms(deadline, onde="externo", recebido=chave)
        if amb.coletor_externo is None:
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="externo",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_CONTEUDOS,
                cura="nenhum coletor de fonte externa está configurado para este quesito",
            )
        origem, dados_ext = amb.coletor_externo(chave, restante)
        carimbo = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return AlvoColhido(
            chave_canonica=chave,
            classe=classe,
            plano="externo",
            retrato_colhido=f"externo:{origem}@{carimbo}",
            dados=dados_ext,
        )

    if quesito.contra_o_que == "producao":
        restante = _prazo_restante_ms(deadline, onde="producao", recebido=chave)
        sondas = amb.sondas_host if amb.sondas_host is not None else SondasHost()
        alvo_sonda = AlvoSonda(chave_pedida=chave, chave_canonica=chave, classe=classe)
        try:
            obj_sonda = sondas.ler_objeto(alvo_sonda, SeletorSonda(), restante)
        except Recusa as exc:
            if exc.saida == 5:
                raise
            if exc.saida == 1:
                raise
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde=exc.onde or "sondas-host",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_PRODUCAO,
                cura=exc.cura or f"sonda local de host indisponível para '{chave}'",
            ) from exc
        servido_dados = json.loads(obj_sonda.dados.decode("utf-8"))
        declarado: Any = None
        if fichario is not None:
            try:
                declarado = fichario.ler_alvo(chave)
            except Recusa as exc:
                parcial = VereditoItem(
                    alvo=chave,
                    resultado="nao-sei",
                    constatacao="inconclusivo",
                    servido=servido_dados,
                    retrato_colhido=f"servido:{obj_sonda.versao}",
                )
                raise ErroVerificacaoParcial(
                    Recusa(
                        5,
                        "parte-nao-olhada",
                        onde="declarado",
                        recebido=sanitizar_recebido(chave),
                        regra=_REGRA_PRODUCAO,
                        cura=f"lado declarado indisponível ({exc.cura}); retrato servido preservado",
                    ),
                    (parcial,),
                ) from exc
        return AlvoColhido(
            chave_canonica=chave,
            classe=classe,
            plano="producao",
            retrato_colhido=f"servido:{obj_sonda.versao}",
            dados={"servido": servido_dados, "declarado": declarado},
        )

    # Plano `construcao`: leitor único primeiro quando injetado, depois fichário da Olaria.
    _prazo_restante_ms(deadline, onde="construcao", recebido=chave)
    if amb.cliente_leitor is not None:
        versao_lida, dados_lidos = _colher_via_leitor_unico(
            pedido, chave, deadline, cliente_leitor=amb.cliente_leitor
        )
        return AlvoColhido(
            chave_canonica=chave,
            classe=classe,
            plano="construcao",
            retrato_colhido=versao_lida,
            dados=dados_lidos,
        )
    if fichario is not None:
        alvo_f = fichario.ler_alvo(chave)
        if alvo_f is not None:
            return AlvoColhido(
                chave_canonica=alvo_f.chave,
                classe=alvo_f.classe,
                plano="construcao",
                retrato_colhido=alvo_f.sha or alvo_f.versao or "vigente",
                dados=alvo_f,
            )
    versao_lida, dados_lidos = _colher_via_leitor_unico(pedido, chave, deadline)
    return AlvoColhido(
        chave_canonica=chave,
        classe=classe,
        plano="construcao",
        retrato_colhido=versao_lida,
        dados=dados_lidos,
    )


def _resolver_commit_git(origem: Path, revisao: str) -> str | None:
    if not origem.is_dir():
        return None
    eh_bare = (origem / "HEAD").is_file() and not (origem / ".git").exists()
    cmd = (
        ["git", "--git-dir", str(origem), "rev-parse", "--verify", f"{revisao}^{{commit}}"]
        if eh_bare
        else ["git", "-C", str(origem), "rev-parse", "--verify", f"{revisao}^{{commit}}"]
    )
    if not eh_bare and not (origem / ".git").exists():
        return None
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None


def extrair_arvore_limpa(
    origem: Path,
    revisao: str,
    *,
    pilha: ExitStack | None = None,
) -> tuple[Path, str] | None:
    """Extrai árvore limpa de `revisao` a partir de `origem` (worktree ou espelho bare)."""
    sha_full = _resolver_commit_git(origem, revisao)
    if sha_full is None:
        return None
    tmp = Path(tempfile.mkdtemp(prefix=f"pf-verif-{sha_full[:8]}-"))
    if pilha is not None:
        pilha.callback(shutil.rmtree, tmp, True)
    proc_clone = subprocess.run(
        ["git", "clone", "--shared", "--no-checkout", "--quiet", str(origem), str(tmp)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc_clone.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        return None
    proc_co = subprocess.run(
        ["git", "-C", str(tmp), "-c", "advice.detachedHead=false", "checkout", "--detach", "--quiet", sha_full],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc_co.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        return None
    sha_main_origem = _resolver_sha_main(origem)
    if sha_main_origem:
        subprocess.run(
            ["git", "-C", str(tmp), "update-ref", "refs/remotes/origin/main", sha_main_origem],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    return tmp, sha_full


def _resolver_espelho_git(raiz: Path | None) -> Path | None:
    if raiz is None or not raiz.is_dir():
        return None
    if (raiz / ".git").exists() or (raiz / "HEAD").is_file():
        return raiz
    espelho = raiz.parent / ".repo.git"
    if espelho.is_dir() and (espelho / "HEAD").is_file():
        return espelho
    return None


def _resolver_sha_main(raiz: Path | None) -> str:
    origem = _resolver_espelho_git(raiz)
    if origem is None:
        return ""
    eh_bare = (origem / "HEAD").is_file() and not (origem / ".git").exists()
    base_cmd = ["git", "--git-dir", str(origem)] if eh_bare else ["git", "-C", str(origem)]
    for ref in ("origin/main", "main", "refs/remotes/origin/main", "refs/heads/main"):
        proc = subprocess.run(
            [*base_cmd, "rev-parse", "--verify", f"{ref}^{{commit}}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    return ""


def _carregar_json_arquivo(caminho: Path) -> Any:
    if not caminho.is_file():
        return None
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _familia_da_stack_release(stack: str, rel_raiz: Path) -> str:
    if stack.startswith("platafirma-") or stack == "abertura":
        return stack
    proj_dir = Path(os.environ.get("PF_PROJECOES_DIR") or str(rel_raiz / "projecoes")) / "current"

    fam_arq = Path(os.environ.get("PLATAFIRMA_FAMILIAS") or str(proj_dir / "familias.json"))
    dados_fam = _carregar_json_arquivo(fam_arq)
    candidato = f"platafirma-{stack}"
    if isinstance(dados_fam, Mapping):
        fams = dados_fam.get("familias")
        if isinstance(fams, Mapping) and candidato in fams:
            return candidato
        if isinstance(fams, list) and candidato in fams:
            return candidato

    topo_arq = Path(os.environ.get("PLATAFIRMA_TOPOLOGIA") or str(proj_dir / "stacks.json"))
    dados_topo = _carregar_json_arquivo(topo_arq)
    if isinstance(dados_topo, Mapping) and "stacks" in dados_topo:
        proc = dados_topo.get("procedencia")
        if not (isinstance(proc, Mapping) and proc.get("versao_formato") != 1):
            itens = dados_topo.get("stacks") or []
        else:
            itens = []
    elif isinstance(dados_topo, list):
        itens = dados_topo
    elif isinstance(dados_topo, Mapping):
        itens = [dados_topo]
    else:
        itens = []
    for item in itens:
        if isinstance(item, Mapping) and item.get("slug") == stack and item.get("repo"):
            return str(item["repo"]).strip()

    if (rel_raiz / candidato).is_dir():
        return candidato
    return stack


def _achar_diretorio_release(dir_fam: Path, sha_alvo: str) -> tuple[Path, str] | None:
    if sha_alvo:
        exato = dir_fam / sha_alvo
        if exato.is_dir():
            return exato.resolve(), exato.name
        if dir_fam.is_dir():
            cands = [
                d
                for d in sorted(dir_fam.iterdir())
                if d.is_dir()
                and not d.name.startswith(".")
                and d.name != "current"
                and d.name.startswith(sha_alvo)
            ]
            if len(cands) == 1:
                return cands[0].resolve(), cands[0].name
        return None
    atual = dir_fam / "current"
    if atual.is_dir():
        real = atual.resolve()
        return real, real.name
    return None


def leitor_arvore_release(chave: str, _substrato: str | None = None) -> AlvoVerificado | None:
    """Resolve `release:<stack>[:<sha>]` na árvore montada em `PF_RELEASE_RAIZ`."""
    if not chave.startswith("release:"):
        return None
    resto = chave.removeprefix("release:")
    stack, sep, sha_alvo = resto.partition(":")
    stack = stack.strip()
    sha_alvo = sha_alvo.strip()
    invalido = (
        not resto
        or not stack
        or (sep and not sha_alvo)
        or ":" in sha_alvo
        or "/" in stack
        or ".." in stack
        or "/" in sha_alvo
        or ".." in sha_alvo
    )
    if invalido:
        raise Recusa(
            2,
            "chave-invalida",
            onde="alvo",
            recebido=sanitizar_recebido(chave),
            regra=_REGRA_CONTEUDOS,
            cura="use release:<stack> ou release:<stack>:<sha> sem '..' nem separadores de caminho",
            proximo="ops listar arvore-da-release release",
        )

    rel_raiz = Path(
        os.environ.get("PF_RELEASE_RAIZ")
        or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    )
    familia = _familia_da_stack_release(stack, rel_raiz)
    dir_fam = rel_raiz / familia
    achado = _achar_diretorio_release(dir_fam, sha_alvo)
    if achado is None:
        return None
    real, sha_dir = achado

    origem_git = _resolver_espelho_git(real)
    sha_full = _resolver_commit_git(origem_git, sha_alvo or sha_dir) if origem_git is not None else None
    sha_efetivo = sha_full or sha_dir
    sha_main = _resolver_sha_main(real)

    sha_anterior = ""
    atual = dir_fam / "current"
    if atual.is_dir():
        ant_dir = atual.resolve().name
        ant_full = (_resolver_commit_git(origem_git, ant_dir) if origem_git is not None else None) or ant_dir
        if ant_full and ant_full != sha_efetivo and ant_dir != sha_dir:
            sha_anterior = ant_full

    return AlvoVerificado(
        chave=chave,
        classe="release",
        slug=resto,
        versao=sha_efetivo,
        raiz=real,
        familia=familia,
        sha=sha_efetivo,
        sha_main=sha_main,
        sha_anterior=sha_anterior,
    )


def _enriquecer_alvo_repositorio(
    alvo: AlvoVerificado,
    pedido: PedidoVerificacao,
) -> AlvoVerificado:
    sha_efetivo = (
        alvo.sha
        or (alvo.versao if _RE_SHA.fullmatch(alvo.versao) else "")
        or pedido.sha
        or pedido.revisao
        or ""
    )
    sha_main = alvo.sha_main or pedido.sha_main or _resolver_sha_main(alvo.raiz)
    return AlvoVerificado(
        chave=alvo.chave,
        classe=alvo.classe,
        slug=alvo.slug,
        versao=alvo.versao,
        raiz=alvo.raiz,
        caminho=alvo.caminho,
        texto=alvo.texto,
        familia=alvo.familia or alvo.slug,
        card=alvo.card or pedido.card or "",
        sha=sha_efetivo,
        sha_main=sha_main,
        sha_anterior=alvo.sha_anterior,
    )


def _enriquecer_alvo_release(
    alvo: AlvoVerificado,
    pedido: PedidoVerificacao,
) -> AlvoVerificado:
    sha_efetivo = alvo.sha or (alvo.versao if _RE_SHA.fullmatch(alvo.versao) else "")
    sha_main = alvo.sha_main or pedido.sha_main or _resolver_sha_main(alvo.raiz)
    return AlvoVerificado(
        chave=alvo.chave,
        classe=alvo.classe,
        slug=alvo.slug,
        versao=alvo.versao,
        raiz=alvo.raiz,
        caminho=alvo.caminho,
        texto=alvo.texto,
        familia=alvo.familia,
        card=alvo.card or pedido.card or "",
        sha=sha_efetivo,
        sha_main=sha_main,
        sha_anterior=alvo.sha_anterior,
    )


def _tarefas_bin() -> str:
    sob = (os.environ.get("PF_LINT_TAREFAS") or "").strip()
    if sob:
        return sob
    local = Path(__file__).resolve().parents[2] / "bin" / "tarefas"
    return str(local) if local.is_file() else "tarefas"


def _recusa_card_inexistente(chave: str, num: str) -> Recusa:
    return Recusa(
        1,
        "card-inexistente",
        onde="alvo",
        recebido=sanitizar_recebido(chave),
        regra=_REGRA_CONTEUDOS,
        cura=f"o card '{chave}' não foi encontrado; a existência de card se lê por tarefas ler",
        proximo=f"tarefas ler {num}",
    )


def _importar_leitor_rastreador() -> tuple[Any, type[Exception]]:
    bin_dir = str(Path(__file__).resolve().parents[2] / "bin")
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    from _lint.esteira import FonteIndisponivel
    from _lint.servico import _LeitorRastreadorReal

    return _LeitorRastreadorReal, FonteIndisponivel


def _item_card_terminal(item: Mapping[str, Any]) -> bool:
    if str(item.get("estado_natureza") or "").strip().lower() == "terminal":
        return True
    if str(item.get("estado_fase") or "").strip().lower() == "terminal":
        return True
    for campo in ("estado", "estado_derivado"):
        val = _sem_acento(str(item.get(campo) or "").strip().lower())
        if val in _ESTADOS_TERMINAIS_CARD:
            return True
    return False


def _ler_item_rastreador(
    chave: str,
    num: str,
    *,
    rastreador: Any | None,
    prazo_s: float,
) -> Mapping[str, Any]:
    if rastreador is not None:
        if callable(getattr(rastreador, "_ler_item", None)):
            return rastreador._ler_item(num) or {"_inexistente": True}
        if callable(getattr(rastreador, "ler_card", None)):
            res = rastreador.ler_card(num)
            if not res:
                return {"_inexistente": True}
            return res if isinstance(res, Mapping) else {}
    leitor_cls, erro_cls = _importar_leitor_rastreador()
    leitor = leitor_cls(fim=time.monotonic() + max(1.0, float(prazo_s)))
    try:
        return leitor._ler_item(num)
    except erro_cls as exc:
        msg = str(exc)
        if "prazo esgotado" in msg.lower():
            raise Recusa(
                5,
                "tempo-esgotado",
                onde="rastreador",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_CONTEUDOS,
                cura=f"tempo esgotado ao consultar '{chave}' na API do rastreador: {msg}",
            ) from exc
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="rastreador",
            recebido=sanitizar_recebido(chave),
            regra=_REGRA_CONTEUDOS,
            cura=f"a API do rastreador não respondeu ao consultar '{chave}': {msg}",
        ) from exc


def carregar_alvo_card(
    chave: str,
    *,
    rastreador: Any | None = None,
    fichario: LeitorFichario | None = None,
    prazo_s: float = 30.0,
) -> AlvoVerificado:
    """Lê `card:<n>` pela API do rastreador e devolve o alvo com classe `card` e fluxo."""
    _ = fichario
    num = chave.split(":", 1)[1].lstrip("#") if ":" in chave else chave.lstrip("#")
    item = _ler_item_rastreador(chave, num, rastreador=rastreador, prazo_s=prazo_s)
    if item.get("_inexistente"):
        raise _recusa_card_inexistente(chave, num)
    if _item_card_terminal(item):
        raise Recusa(
            1,
            "card-terminal",
            onde="rastreador",
            recebido=sanitizar_recebido(chave),
            regra=_REGRA_CONTEUDOS,
            cura=f"o card #{num} já está encerrado no rastreador e não se verifica; siga pelos cards abertos",
            proximo="tarefas listar",
        )
    fluxo = str(item.get("fluxo") or "").strip()
    fluxo_versao = str(item.get("fluxo_versao") or "").strip()
    return AlvoVerificado(
        chave=f"card:{num}",
        classe="card",
        slug=num,
        versao="vigente",
        card=num,
        fluxo=fluxo,
        fluxo_versao=fluxo_versao,
    )


def _alvo_simbolico(chave: str, classe_alvo: str) -> AlvoVerificado:
    slug = chave.split(":", 1)[1] if ":" in chave else chave
    return AlvoVerificado(chave=chave, classe=classe_alvo, slug=slug, versao="vigente")


def _carregar_alvo_prosa_inline(chave: str, conteudo_ensaio: bytes | None = None) -> AlvoVerificado:
    if conteudo_ensaio is not None:
        texto = conteudo_ensaio.decode("utf-8", errors="replace")
    else:
        if sys.stdin.isatty():
            raise Recusa(
                2,
                "chave-invalida",
                onde="stdin",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_CONTEUDOS,
                cura="envie o texto a verificar na entrada padrão (stdin) ao chamar casa verificar prosa ou casa verificar -",
                proximo="casa verificar prosa --regua gabarito:marcas-pt-br",
            )
        texto = sys.stdin.read()
    if not texto.strip():
        raise Recusa(
            2,
            "chave-invalida",
            onde="stdin",
            recebido="",
            regra=_REGRA_CONTEUDOS,
            cura="envie texto não vazio em stdin ao chamar casa verificar prosa ou casa verificar -",
            proximo="casa verificar prosa --regua gabarito:marcas-pt-br",
        )
    digest = hashlib.sha256(texto.encode("utf-8")).hexdigest()[:16]
    return AlvoVerificado(
        chave=CHAVE_PROSA_INLINE,
        classe=CLASSE_PROSA_INLINE,
        slug="inline",
        versao=f"ensaio:sha256:{digest}",
        caminho="stdin",
        texto=texto,
    )


def _carregar_alvo_figura_inline(chave: str, conteudo_ensaio: bytes | None = None) -> AlvoVerificado:
    if conteudo_ensaio is not None:
        texto = conteudo_ensaio.decode("utf-8", errors="replace")
    else:
        if sys.stdin.isatty():
            raise Recusa(
                2,
                "chave-invalida",
                onde="stdin",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_CONTEUDOS,
                cura="envie o HTML da figura na entrada padrão (stdin) ao chamar casa verificar figura",
                proximo="casa verificar figura",
            )
        texto = sys.stdin.read()
    if not texto.strip():
        raise Recusa(
            2,
            "chave-invalida",
            onde="stdin",
            recebido="",
            regra=_REGRA_CONTEUDOS,
            cura="envie HTML não vazio em stdin ao chamar casa verificar figura",
            proximo="casa verificar figura",
        )
    digest = hashlib.sha256(texto.encode("utf-8")).hexdigest()[:16]
    return AlvoVerificado(
        chave=CHAVE_FIGURA_INLINE,
        classe=CLASSE_FIGURA_INLINE,
        slug="inline",
        versao=f"ensaio:sha256:{digest}",
        caminho="stdin",
        texto=texto,
    )


def _ler_html_local(caminho: Path) -> str | None:
    try:
        conteudo = caminho.read_text(encoding="utf-8")
    except OSError:
        return None
    return conteudo if conteudo.strip() else None


def _achar_html_na_release(classe_alvo: str, slug: str) -> tuple[Path, str, str] | None:
    release_casa = _pasta_release_casa()
    partes = slug.split(":")
    base = release_casa / "instancias" / classe_alvo
    candidatos = [base / ("/".join(partes) + ".html")]
    if len(partes) == 1 and base.is_dir():
        candidatos.extend(sorted(base.glob(f"*-{partes[0]}.html")))
    for cand in candidatos:
        html = _ler_html_local(cand)
        if html is not None:
            return release_casa, cand.relative_to(release_casa).as_posix(), html
    return None


def _resolver_html_chave_visual(
    chave: str,
    classe_alvo: str,
    fichario: LeitorFichario,
) -> AlvoVerificado:
    slug = chave.split(":", 1)[1] if ":" in chave else chave
    alvo = fichario.ler_alvo(chave)
    if alvo is not None and alvo.raiz is not None and alvo.caminho:
        arq = alvo.raiz / alvo.caminho
        if arq.suffix.lower() != ".html":
            arq = arq.with_suffix(".html")
        html = _ler_html_local(arq)
        if html is not None:
            rel = arq.relative_to(alvo.raiz).as_posix()
            return AlvoVerificado(
                chave=alvo.chave,
                classe=alvo.classe,
                slug=alvo.slug,
                versao=alvo.versao,
                raiz=alvo.raiz,
                caminho=rel,
                texto=html,
            )
    achado = _achar_html_na_release(classe_alvo, slug)
    if achado is not None:
        raiz_casa, rel, html = achado
        versao = alvo.versao if alvo is not None else "vigente"
        return AlvoVerificado(
            chave=chave,
            classe=classe_alvo,
            slug=slug,
            versao=versao,
            raiz=raiz_casa,
            caminho=rel,
            texto=html,
        )
    raise Recusa(
        1,
        "alvo-inexistente",
        onde="alvo",
        recebido=sanitizar_recebido(chave),
        regra=_REGRA_CONTEUDOS,
        cura=(
            f"não há arquivo HTML local disponível para '{chave}'; "
            "envie o HTML na entrada padrão com `casa verificar figura`"
        ),
        proximo="casa verificar figura",
    )


def _eh_chamada_prosa(pedido: PedidoVerificacao, reguas_chaves: Sequence[str]) -> bool:
    if pedido.densidade or pedido.intento or pedido.lingua or pedido.classe_prosa:
        return True
    todas = (*pedido.reguas, *reguas_chaves)
    for ch in todas:
        if not ch.startswith(PREFIXOS_REGUA_ITENS):
            continue
        slug = ch.split(":", 1)[1].strip()
        if slug in SLUGS_GABARITO_PROSA_NOMINAIS or slug.startswith("prosa-"):
            return True
    return False


def _enriquecer_alvo_prosa(
    alvo: AlvoVerificado,
    pedido: PedidoVerificacao,
    fichario: LeitorFichario,
    reguas_chaves: Sequence[str],
) -> AlvoVerificado:
    chaves_consulta = tuple(dict.fromkeys((*pedido.reguas, *reguas_chaves)))
    genero_da_regua = next(
        (GABARITO_PARA_GENERO[c] for c in chaves_consulta if c in GABARITO_PARA_GENERO),
        None,
    )
    eh_ref_classe = False
    if pedido.classe_prosa:
        classe_shape: str | None = pedido.classe_prosa
    elif alvo.classe == "shape":
        classe_shape = alvo.slug
        eh_ref_classe = True
    elif alvo.classe != CLASSE_PROSA_INLINE:
        classe_shape = alvo.classe
        eh_ref_classe = bool(alvo.caminho and alvo.caminho.startswith("referencias/classes/"))
    else:
        classe_shape = None

    genero_shape: str | None = None
    genero_ref_shape: str | None = None
    densidade_shape: str | None = None
    leitor_shape = getattr(fichario, "ler_prosa_shape", None)
    if classe_shape and callable(leitor_shape):
        genero_shape, genero_ref_shape, densidade_shape = leitor_shape(classe_shape)
    if alvo.classe == "doc":
        genero_shape = alvo.slug.split(":", 1)[0]

    genero_efetivo = genero_da_regua or (
        (genero_ref_shape or genero_shape) if eh_ref_classe else genero_shape
    )
    intento_gen, densidade_gen, lingua_gen = REGISTRO_PADRAO_GENERO.get(
        genero_efetivo or "", (None, None, None)
    )
    densidade_efetiva = (
        pedido.densidade or densidade_shape or densidade_gen or DENSIDADE_PADRAO_CASA
    )
    intento_efetivo = pedido.intento or intento_gen or ""
    lingua_efetiva = pedido.lingua or lingua_gen or LINGUA_PADRAO_CASA
    return AlvoVerificado(
        chave=alvo.chave,
        classe=alvo.classe,
        slug=alvo.slug,
        versao=alvo.versao,
        raiz=alvo.raiz,
        caminho=alvo.caminho,
        texto=alvo.texto,
        familia=alvo.familia,
        card=alvo.card,
        sha=alvo.sha,
        sha_main=alvo.sha_main,
        sha_anterior=alvo.sha_anterior,
        fluxo=alvo.fluxo,
        fluxo_versao=alvo.fluxo_versao,
        intento=intento_efetivo,
        densidade=densidade_efetiva,
        lingua=lingua_efetiva,
    )


def _enriquecer_alvo_tela(
    alvo: AlvoVerificado,
    pedido: PedidoVerificacao,
    *,
    pacote_visual: PacoteVisualColhido | None = None,
) -> AlvoVerificado:
    versao_ef = pacote_visual.retrato_base if pacote_visual is not None else alvo.versao
    sha_ef = pacote_visual.retrato_base if pacote_visual is not None else alvo.sha
    return AlvoVerificado(
        chave=alvo.chave,
        classe=alvo.classe,
        slug=alvo.slug,
        versao=versao_ef,
        raiz=alvo.raiz,
        caminho=alvo.caminho,
        texto=alvo.texto,
        familia=alvo.familia,
        card=alvo.card or pedido.card or "",
        sha=sha_ef,
        sha_main=alvo.sha_main,
        sha_anterior=alvo.sha_anterior,
        fluxo=alvo.fluxo,
        fluxo_versao=alvo.fluxo_versao,
        intento=alvo.intento,
        densidade=alvo.densidade,
        lingua=alvo.lingua,
        recorte=pedido.recorte or alvo.recorte,
        pacote_visual=pacote_visual or alvo.pacote_visual,
    )


def carregar_alvos(  # noqa: PLR0913 -- argumentos opcionais preservam compatibilidade
    pedido: PedidoVerificacao,
    classe_alvo: str,
    fichario: LeitorFichario,
    *,
    leitor_arvore: Callable[[str, str | None], AlvoVerificado | None] | None = None,
    rastreador: Any | None = None,
    reguas_chaves: Sequence[str] = (),
    pilha: ExitStack | None = None,
    sondas_host: SondasHost | None = None,
) -> tuple[AlvoVerificado, ...]:
    """Carrega todos os alvos da chamada sob o mesmo fichário/retrato e prazo monotônico."""
    deadline = time.monotonic() + max(0.5, float(pedido.prazo_s))
    alvos: list[AlvoVerificado] = []
    revisao = pedido.sha or pedido.revisao
    substrato_arvore = f"revisao:{revisao}" if revisao else pedido.substrato
    eh_prosa = _eh_chamada_prosa(pedido, reguas_chaves)
    for chave in pedido.alvos:
        restante_ms = _prazo_restante_ms(deadline, onde="coleta", recebido=chave)
        if classe_alvo == CLASSE_PROSA_INLINE:
            alvo_inline = _carregar_alvo_prosa_inline(chave, pedido.conteudo_ensaio)
            alvos.append(_enriquecer_alvo_prosa(alvo_inline, pedido, fichario, reguas_chaves))
            continue
        if chave == CHAVE_FIGURA_INLINE:
            alvos.append(_carregar_alvo_figura_inline(chave, pedido.conteudo_ensaio))
            continue
        if REGUA_CONFERIR_DIAGRAMAS in pedido.reguas and classe_alvo in CLASSES_VISUAL:
            alvos.append(_resolver_html_chave_visual(chave, classe_alvo, fichario))
            continue
        if classe_alvo in ("estrato", "tipo-de-ligacao", "acervo", "copia"):
            alvos.append(_alvo_simbolico(chave, classe_alvo))
            continue
        if classe_alvo == "card":
            alvos.append(
                carregar_alvo_card(
                    chave,
                    rastreador=rastreador,
                    fichario=fichario,
                    prazo_s=max(1.0, restante_ms / 1000.0),
                )
            )
            continue
        alvo: AlvoVerificado | None = None
        # Em `casa`, a prosa do componente é a do documento da ficha, e não a árvore de código.
        le_documento = pedido.verbo == "casa" and eh_prosa and classe_alvo == "componente"
        if classe_alvo in _CLASSES_CODIGO and leitor_arvore is not None and not le_documento:
            alvo = leitor_arvore(chave, substrato_arvore)
        if alvo is None:
            alvo = fichario.ler_alvo(chave)
        if alvo is None:
            raise Recusa(
                1,
                "alvo-inexistente",
                onde="alvo",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_CONTEUDOS,
                cura=f"o alvo '{chave}' não foi encontrado no substrato",
                proximo=f"busca ler {chave}",
            )
        if classe_alvo == "repositorio":
            alvo = _enriquecer_alvo_repositorio(alvo, pedido)
        elif classe_alvo == "release":
            alvo = _enriquecer_alvo_release(alvo, pedido)
        elif classe_alvo == "tela" and (
            any(r in REGUAS_VISUAL_TELAS for r in (*pedido.reguas, *reguas_chaves))
            or pedido.recorte is not None
        ):
            alvo = _enriquecer_alvo_tela(alvo, pedido)
            todas_reguas = (*pedido.reguas, *reguas_chaves)
            if pilha is not None and any(r in REGUAS_VISUAL_TELAS for r in todas_reguas):
                plano_visual: PlanoVerificacao = (
                    "producao" if REGUA_CONFERIR_TELAS_PRODUCAO in todas_reguas else "construcao"
                )
                pacote = colher_pacote_visual(
                    pedido,
                    alvo,
                    sondas=sondas_host,
                    pilha=pilha,
                    prazo_s=max(1.0, restante_ms / 1000.0),
                    plano=plano_visual,
                )
                alvo = _enriquecer_alvo_tela(alvo, pedido, pacote_visual=pacote)
        elif eh_prosa or REGUA_PROSA_REGISTRO in reguas_chaves:
            alvo = _enriquecer_alvo_prosa(alvo, pedido, fichario, reguas_chaves)
        alvos.append(alvo)
    return tuple(alvos)
