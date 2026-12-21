"""teste — adaptador do verificador para o executor de testes e a suíte de testes (card #4454).

Com uma ficha de teste, chama direto o executor de testes (`suite.executor.julgar_ficha`)
no processo do verbo. Com duas ou mais fichas, delega à suíte de testes pela interface
`DelegadorSuite` (que a story #4455 liga ao ato `despachar`).
"""
from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from busca.catalogo_db import SQL_FICHA_INTEIRA
from cliente_io.recusa import Recusa
from cliente_io.retrato import Retrato
from suite.admissao import OlariaIndisponivelErro
from suite.executor import (
    ErroExecutorTestes,
    OpcoesExecucaoTeste,
    VereditoTeste,
    julgar_ficha,
)
from suite.motor import (
    GABARITO_COBERTURA,
    ErroLaudoSuite,
    _importar_servico_lint,
    julgar_guarda_sincronizacao,
    julgar_guarda_subida,
    julgar_laudo,
)
from suite.padroes import resolver_paciencia, resolver_prazo_caso
from suite.promocao import converter_veredito_lint_em_teste, selecionar_testes_promocao
from suite.selecao import descobrir_arquivos_teste
from suite.subida import (
    _coletar_vinculos_arvore,
    _indexar_fichas_componentes,
    _mapear_arquivos_mudados,
)
from suite.vinculo import ler_vinculo

from ..conteudos import _tarefas_bin
from ..emissao import resolver_versao_servico_real
from ..tipos import (
    MOTOR_SUITE_TESTES,
    PRAZO_PADRAO_S,
    PRAZO_PADRAO_TESTE_S,
    SERVICO_EXECUTOR_TESTES,
    VERSAO_CONTRATO,
    AlvoColhido,
    AlvoVerificado,
    AmbienteVerificacao,
    Apontamento,
    ErroVerificacaoParcial,
    NaoJulgado,
    QuesitoResolvido,
    ReguaCasada,
    ReguaFicha,
    ResultadoJulgamento,
    VereditoEmitido,
    VereditoItem,
)
from . import traduzir_apontamentos

_REGRA_TESTE = "ato:verificar §Qual é a forma e a regra de unidade da chamada?"
_MIN_TESTES_SUITE = 2
_NIVEL_TASK = 3
_SAIDA_INDETERMINAVEL = 5


def _raiz_do_alvo(alvo: AlvoVerificado) -> Path:
    if alvo.raiz is not None:
        return alvo.raiz
    raise Recusa(
        3,
        "dependencia-sem-resposta",
        onde="alvo",
        recebido=alvo.chave,
        regra=_REGRA_TESTE,
        cura=f"o alvo '{alvo.chave}' não trouxe árvore de construção resolvida para executar testes",
    )


def _traduzir_veredito_teste(vt: VereditoTeste, versao_regua: str = "") -> VereditoItem:
    return VereditoItem(
        alvo=vt.alvo,
        resultado=vt.resultado,
        constatacao=vt.constatacao,
        apontamentos=traduzir_apontamentos(vt.apontamentos),
        modo=vt.modo,
        quesito=vt.quesito,
        chave=vt.chave,
        motor=vt.motor,
        versao_servico=resolver_versao_servico_real(vt.versao_servico),
        versao_regua=versao_regua,
        marca_catraca=getattr(vt, "marca_catraca", None),
        contexto=vt.contexto,
        metodo=vt.metodo,
        reutilizavel=vt.reutilizavel,
        motivo_sem_reuso=vt.motivo_sem_reuso,
    )


def _extrair_servicos_e_lados(
    stack_slug: str,
    familia: str,
    ambiente: AmbienteVerificacao,
) -> tuple[tuple[str, ...], dict[str, str]]:
    fichario = ambiente.fichario_lint
    if fichario is None:
        if ambiente.executor_lint is not None:
            return (), {}
        servico = _importar_servico_lint()
        fichario = servico._LeitorFicharioReal()

    from _lint.esteira import FonteIndisponivel
    from _lint.esteira_cobertura import _eh_fronteira_consumidor, _servicos_da_stack

    try:
        servicos = tuple(_servicos_da_stack(fichario, f"stack:{stack_slug}"))
        fichas_teste = fichario.fichas_de_teste(familia) if hasattr(fichario, "fichas_de_teste") else ()
    except FonteIndisponivel as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="fichario",
            recebido=f"stack:{stack_slug}",
            regra=_REGRA_TESTE,
            cura=str(exc),
        ) from exc

    lados: dict[str, str] = {}
    for ficha in fichas_teste:
        if not isinstance(ficha, Mapping):
            continue
        chave_f = str(ficha.get("chave") or "").strip()
        if chave_f and _eh_fronteira_consumidor(ficha):
            lados[chave_f] = "consumidor"
    return servicos, lados


def _construir_jurado_cobertura_promocao(
    alvo: AlvoVerificado,
    familia: str,
    sha: str,
    ambiente: AmbienteVerificacao,
) -> Any:
    servico = _importar_servico_lint()

    class _JuradoCoberturaPromocao:
        def julgar_cobertura(self, alvo_chave: str, arvore: Path, *, prazo_s: float) -> VereditoTeste:
            alvo_lint = servico.AlvoLint(
                chave=alvo_chave,
                raiz=arvore,
                versao=sha or alvo.versao,
                familia=familia,
                card=alvo.card,
                sha=sha,
                sha_main=alvo.sha_main,
                sha_anterior=alvo.sha_anterior,
            )
            if ambiente.executor_lint is not None:
                vereditos_lint = ambiente.executor_lint(
                    (GABARITO_COBERTURA,), [alvo_lint], prazo_s=prazo_s
                )
            else:
                vereditos_lint = servico.julgar(
                    (GABARITO_COBERTURA,),
                    [alvo_lint],
                    prazo_s=prazo_s,
                    ambiente=ambiente.ambiente_chave,
                    gravador_contexto=ambiente.gravador_contexto,
                    relogio=ambiente.relogio,
                    sujeito=ambiente.sujeito,
                    sessao=ambiente.sessao,
                    listas_reguas=ambiente.listas_reguas,
                    fichario=ambiente.fichario_lint,
                    rastreador=ambiente.rastreador,
                    git=ambiente.git,
                )
            return converter_veredito_lint_em_teste(vereditos_lint[0], quesito=GABARITO_COBERTURA)

    return _JuradoCoberturaPromocao()


def executar_promocao_suite(
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
) -> VereditoEmitido:
    """Executa a guarda da promoção (`release:<stack>:<sha>` × `gabarito:cobertura`) na suíte."""
    if len(alvos) != 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="alvo",
            recebido=", ".join(a.chave for a in alvos),
            regra=_REGRA_TESTE,
            cura="a guarda da promoção aceita exatamente um alvo release:<stack>:<sha> por chamada",
        )
    alvo = alvos[0]
    raiz = _raiz_do_alvo(alvo)
    stack_raw, _, sha_slug = alvo.slug.partition(":")
    stack_slug = stack_raw.strip()
    sha = (alvo.sha or sha_slug or alvo.versao or "").strip()
    familia = (alvo.familia or stack_slug).strip()

    servicos, lados = _extrair_servicos_e_lados(stack_slug, familia, ambiente)
    try:
        chaves_fichas = selecionar_testes_promocao(raiz, stack_slug, servicos, lados_por_ficha=lados)
    except ErroExecutorTestes as exc:
        raise Recusa(
            exc.saida,
            exc.codigo,
            onde="executor-de-testes",
            recebido=alvo.chave,
            regra=_REGRA_TESTE,
            cura=exc.detalhe,
        ) from exc

    jurado_cob = _construir_jurado_cobertura_promocao(alvo, familia, sha, ambiente)
    opcoes = _montar_opcoes_suite(alvo, sha, ambiente)
    try:
        laudo = julgar_laudo(chaves_fichas, raiz, opcoes=opcoes, jurado_cobertura=jurado_cob)
    except ErroLaudoSuite as exc:
        _levantar_erro_laudo(exc, alvo)

    itens = tuple(_traduzir_veredito_teste(v) for v in laudo.vereditos)
    apontamentos = tuple(ap for item in itens for ap in item.apontamentos) + traduzir_apontamentos(
        laudo.apontamentos
    )
    versao_motor = resolver_versao_servico_real(laudo.versao_motor)
    chave = (
        f"{alvo.chave}@{sha or alvo.versao}|{MOTOR_SUITE_TESTES}@{versao_motor}"
        f"|{GABARITO_COBERTURA}|{ambiente.ambiente_chave}"
    )
    return VereditoEmitido(
        versao_contrato=VERSAO_CONTRATO,
        resultado=laudo.resultado,
        constatacao=laudo.constatacao,
        modo="enquadrou",
        quesito=GABARITO_COBERTURA,
        chave=chave,
        motor=MOTOR_SUITE_TESTES,
        itens=itens,
        apontamentos=apontamentos,
        marca_catraca=laudo.marca_catraca,
    )


def _selecionar_todas_fichas_repositorio(raiz: Path) -> tuple[str, ...]:
    try:
        arquivos = descobrir_arquivos_teste(raiz)
    except OSError as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="suite-de-testes",
            recebido=str(raiz),
            regra=_REGRA_TESTE,
            cura=f"falha ao percorrer árvore do repositório '{raiz}': {exc}",
        ) from exc
    chaves: list[str] = []
    for arq in arquivos:
        try:
            vinculo = ler_vinculo(arq)
        except OSError:
            continue
        if vinculo.chave_ficha:
            chaves.append(vinculo.chave_ficha)
    return tuple(dict.fromkeys(chaves))


class _LeitorSubidaBanco:
    """Lê fichas de uma classe via `Retrato` no banco casa para a guarda da subida."""

    def __init__(self, prazo_s: float = 30.0) -> None:
        self._prazo_s = prazo_s
        self._cache: dict[str, list[dict[str, Any]]] = {}

    def ler_fichas(self, classe: str) -> list[dict[str, Any]]:
        if classe in self._cache:
            return self._cache[classe]
        sql = """
            SELECT f.uuid::text AS uuid
              FROM casa.ficha f
              JOIN casa.shape c ON c.uuid = f.classe
             WHERE c.slug = $1
             ORDER BY f.chave_humana
        """
        try:
            with Retrato(prazo=self._prazo_s) as retrato:
                rows = retrato.consultar(sql, classe)
                fichas: list[dict[str, Any]] = []
                for row in rows:
                    det = retrato.consultar(SQL_FICHA_INTEIRA, row["uuid"])
                    if not det or not isinstance(det[0].get("ficha"), Mapping):
                        continue
                    ficha = dict(det[0]["ficha"])
                    if "dados" not in ficha and isinstance(ficha.get("campos"), Mapping):
                        ficha["dados"] = dict(ficha["campos"])
                    fichas.append(ficha)
        except (Recusa, OSError) as exc:
            raise OlariaIndisponivelErro(f"fichário indisponível no banco casa: {exc}") from exc
        self._cache[classe] = fichas
        return fichas


def _arquivos_mudados_repositorio(alvo: AlvoVerificado, raiz: Path) -> tuple[str, ...]:
    origem: Path | None = None
    if (raiz / ".git").exists() or (raiz / "HEAD").is_file():
        origem = raiz
    elif (raiz.parent / ".repo.git" / "HEAD").is_file():
        origem = raiz.parent / ".repo.git"
    if origem is None:
        return ()
    eh_bare = (origem / "HEAD").is_file() and not (origem / ".git").exists()
    base_cmd = ["git", "--git-dir", str(origem)] if eh_bare else ["git", "-C", str(origem)]
    faixa = f"{alvo.sha_main}..{alvo.sha}" if alvo.sha_main and alvo.sha else ""
    if not faixa:
        return ()
    try:
        proc = subprocess.run(
            [*base_cmd, "diff", "--name-only", faixa],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ErroLaudoSuite(
            3,
            "dependencia-sem-resposta",
            f"falha ao executar git diff --name-only em {origem}: {exc}",
        ) from exc
    if proc.returncode != 0:
        detalhe = ((proc.stderr or proc.stdout).strip().splitlines() or [f"exit {proc.returncode}"])[0]
        raise ErroLaudoSuite(
            3,
            "dependencia-sem-resposta",
            f"git diff --name-only falhou em {origem}: {detalhe}",
        )
    return tuple(ln.strip() for ln in proc.stdout.splitlines() if ln.strip())


def _repositorio_do_alvo(alvo: AlvoVerificado) -> str:
    if alvo.familia:
        return alvo.familia.strip()
    if alvo.classe == "repositorio":
        return alvo.slug.strip()
    return ""


def _prazo_efetivo_suite(regua_chave: str, ambiente: AmbienteVerificacao) -> float:
    """Respeita prazo explícito no ambiente; quando no padrão de 60s, aplica o teto da guarda/suíte."""
    if ambiente.prazo_s != PRAZO_PADRAO_S:
        return ambiente.prazo_s
    if regua_chave in ("suite:subida", "suite:regressivo"):
        paciencia = resolver_paciencia("subida") or 900.0
        return max(1080.0, paciencia + 180.0)
    if regua_chave == "suite:sincronizacao":
        paciencia = resolver_paciencia("sincronizacao") or 300.0
        return max(360.0, paciencia + 60.0)
    return PRAZO_PADRAO_TESTE_S


def _montar_opcoes_suite(
    alvo: AlvoVerificado,
    sha: str,
    ambiente: AmbienteVerificacao,
    *,
    regua_chave: str = "",
) -> OpcoesExecucaoTeste:
    return OpcoesExecucaoTeste(
        alvo=alvo.chave,
        executor_isolado=ambiente.executor_isolado,
        prazo_s=_prazo_efetivo_suite(regua_chave, ambiente),
        ficha_confirmada=True,
        versao_alvo=sha or alvo.versao,
        gravador_contexto=ambiente.gravador_contexto,
        sujeito=ambiente.sujeito,
        sessao=ambiente.sessao,
        ambiente=ambiente.ambiente_chave,
        sonda_entidade=ambiente.sonda_entidade,
        repositorio=_repositorio_do_alvo(alvo),
    )


def _levantar_erro_laudo(exc: ErroLaudoSuite, alvo: AlvoVerificado) -> Any:
    recusa = Recusa(
        exc.saida,
        exc.codigo,
        onde="suite-de-testes",
        recebido=alvo.chave,
        regra=_REGRA_TESTE,
        cura=exc.detalhe,
    )
    if exc.saida == _SAIDA_INDETERMINAVEL and exc.vereditos_parciais:
        parciais = tuple(_traduzir_veredito_teste(v) for v in exc.vereditos_parciais)
        raise ErroVerificacaoParcial(recusa, parciais) from exc
    raise recusa from exc


def _laudo_para_veredito_suite(
    laudo: Any,
    alvo: AlvoVerificado,
    regua_chave: str,
    sha: str,
    ambiente: AmbienteVerificacao,
) -> VereditoEmitido:
    itens = tuple(_traduzir_veredito_teste(v) for v in laudo.vereditos)
    apontamentos = tuple(ap for item in itens for ap in item.apontamentos) + traduzir_apontamentos(
        laudo.apontamentos
    )
    versao_motor = resolver_versao_servico_real(laudo.versao_motor)
    chave = (
        f"{alvo.chave}@{sha or alvo.versao}|{MOTOR_SUITE_TESTES}@{versao_motor}"
        f"|{regua_chave}|{ambiente.ambiente_chave}"
    )
    alcance = getattr(laudo, "alcance", None)
    medida = {"alcance": dict(alcance)} if isinstance(alcance, Mapping) else None
    return VereditoEmitido(
        versao_contrato=VERSAO_CONTRATO,
        resultado=laudo.resultado,
        constatacao=laudo.constatacao,
        modo="enquadrou",
        quesito=regua_chave,
        chave=chave,
        motor=MOTOR_SUITE_TESTES,
        itens=itens,
        apontamentos=apontamentos,
        marca_catraca=laudo.marca_catraca,
        medida=medida,
    )


def _selecionar_fichas_sincronizacao(
    raiz: Path,
    arquivos_mudados: Sequence[str],
    leitor: Any,
    *,
    repositorio: str = "",
) -> tuple[str, ...]:
    """Seleciona as fichas `teste:<slug>` sem exigência cuja construção ou arquivo mudou."""
    if not arquivos_mudados:
        return ()
    try:
        fichas_comp = leitor.ler_fichas("componente")
        fichas_iface = leitor.ler_fichas("interface")
    except OlariaIndisponivelErro as exc:
        raise ErroLaudoSuite(3, "catalogo-fora", str(exc)) from exc

    prefixos_por_comp, _, _ = _indexar_fichas_componentes(
        fichas_comp, fichas_iface, repositorio=repositorio
    )
    vinculo_por_arquivo, fichas_por_chave = _coletar_vinculos_arvore(raiz)
    componentes_alterados, _, _ = _mapear_arquivos_mudados(
        arquivos_mudados, prefixos_por_comp, vinculo_por_arquivo
    )
    mudados_set = {a.strip("/") for a in arquivos_mudados if a.strip("/")}
    fichas_por_arquivo = {
        vinculo.chave_ficha
        for rel, vinculo in vinculo_por_arquivo.items()
        if rel.strip("/") in mudados_set and vinculo.chave_ficha
    }
    return tuple(
        chave
        for chave in sorted(fichas_por_chave)
        if fichas_por_chave[chave].tem_caso_sem_exige
        and (
            fichas_por_chave[chave].componente in componentes_alterados
            or chave in fichas_por_arquivo
        )
    )


def _construir_jurado_cobertura_sincronizacao(
    alvo: AlvoVerificado,
    familia: str,
    sha: str,
    ambiente: AmbienteVerificacao,
) -> Any:
    servico = _importar_servico_lint()

    def _julgar(alvo_lint: Any, *, prazo_s: float) -> VereditoTeste:
        alvo_efetivo = servico.AlvoLint(
            chave=alvo_lint.chave,
            raiz=alvo_lint.raiz,
            versao=sha or alvo_lint.versao,
            familia=familia or alvo_lint.familia,
            card=alvo.card,
            sha=sha or alvo_lint.sha,
            sha_main=alvo.sha_main or alvo_lint.sha_main,
            sha_anterior=alvo.sha_anterior,
        )
        if ambiente.executor_lint is not None:
            vereditos_lint = ambiente.executor_lint(
                (GABARITO_COBERTURA,), [alvo_efetivo], prazo_s=prazo_s
            )
        else:
            vereditos_lint = servico.julgar(
                (GABARITO_COBERTURA,),
                [alvo_efetivo],
                prazo_s=prazo_s,
                ambiente=ambiente.ambiente_chave,
                gravador_contexto=ambiente.gravador_contexto,
                relogio=ambiente.relogio,
                sujeito=ambiente.sujeito,
                sessao=ambiente.sessao,
                listas_reguas=ambiente.listas_reguas,
                fichario=ambiente.fichario_lint,
                rastreador=ambiente.rastreador,
                git=ambiente.git,
            )
        return converter_veredito_lint_em_teste(vereditos_lint[0], quesito=GABARITO_COBERTURA)

    return _julgar


def _executar_laudo_sincronizacao(
    alvo: AlvoVerificado,
    raiz: Path,
    sha: str,
    opcoes: OpcoesExecucaoTeste,
    ambiente: AmbienteVerificacao,
) -> Any:
    paciencia_padrao = resolver_paciencia("sincronizacao") or 300.0
    paciencia_efetiva = (
        paciencia_padrao
        if opcoes.prazo_s > paciencia_padrao
        else max(0.01, opcoes.prazo_s * 0.85)
    )
    prazo_caso_efetivo = resolver_prazo_caso("sincronizacao")
    leitor_sinc: Any = (
        ambiente.fichario_lint
        if ambiente.fichario_lint is not None and hasattr(ambiente.fichario_lint, "ler_fichas")
        else _LeitorSubidaBanco(prazo_s=min(30.0, max(1.0, opcoes.prazo_s)))
    )
    arquivos_mudados = _arquivos_mudados_repositorio(alvo, raiz)
    chaves_fichas = _selecionar_fichas_sincronizacao(
        raiz, arquivos_mudados, leitor_sinc, repositorio=_repositorio_do_alvo(alvo)
    )
    familia = (alvo.familia or alvo.slug).strip()
    jurado_cob = _construir_jurado_cobertura_sincronizacao(alvo, familia, sha, ambiente)
    return julgar_guarda_sincronizacao(
        chaves_fichas,
        raiz,
        alvo=alvo.chave,
        sha=sha or alvo.versao,
        sha_main=alvo.sha_main,
        familia=familia,
        opcoes=opcoes,
        jurado_cobertura=jurado_cob,
        paciencia_s=paciencia_efetiva,
        prazo_caso_s=prazo_caso_efetivo,
    )


def _consultar_abrange_via_verbo(card: str, prazo_s: float) -> dict[str, Any] | None:
    """Lê `/itens/{card}/abrange` via `tarefas abrange <card> --json`."""
    try:
        proc = subprocess.run(
            [_tarefas_bin(), "abrange", card, "--json"],
            capture_output=True,
            text=True,
            timeout=max(1.0, min(float(prazo_s), 15.0)),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ErroLaudoSuite(
            3,
            "dependencia-sem-resposta",
            f"rastreador não respondeu ao ler abrange de {card}: {exc}",
        ) from exc
    if proc.returncode in (1, 2):
        return None
    if proc.returncode != 0:
        detalhe = ((proc.stderr or proc.stdout).strip().splitlines() or [f"exit {proc.returncode}"])[0]
        raise ErroLaudoSuite(
            3,
            "dependencia-sem-resposta",
            f"rastreador não respondeu ao ler abrange de {card}: {detalhe}",
        )
    try:
        dados = json.loads(proc.stdout)
    except ValueError:
        return None
    return dados if isinstance(dados, dict) else None


def _normalizar_lista_abrange(bruto: Any) -> tuple[str, ...] | None:
    if bruto is None or isinstance(bruto, (str, bytes)):
        return None
    itens = tuple(str(c).strip() for c in bruto if str(c).strip())
    return itens or None


def _ler_abrange_da_story(
    card: str,
    ambiente: AmbienteVerificacao,
    *,
    prazo_s: float,
) -> tuple[str, ...] | None:
    """Lê a ligação `abrange` da story (ou da story pai quando `card` é task) para a guarda da subida."""
    ident = (card or "").strip()
    if not ident:
        return None
    if ambiente.rastreador is not None:
        leitor_abrange = getattr(ambiente.rastreador, "ler_abrange", None)
        if callable(leitor_abrange):
            return _normalizar_lista_abrange(leitor_abrange(ident))
        return None
    dados = _consultar_abrange_via_verbo(ident, prazo_s)
    if not dados:
        return None
    comps = _normalizar_lista_abrange(dados.get("componentes"))
    if comps:
        return comps
    if dados.get("nivel") == _NIVEL_TASK and dados.get("pai") is not None:
        dados_pai = _consultar_abrange_via_verbo(str(dados["pai"]), prazo_s)
        if dados_pai:
            return _normalizar_lista_abrange(dados_pai.get("componentes"))
    return None


def executar_suite_repositorio(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
) -> VereditoEmitido:
    """Executa a suíte inteira (`suite:regressivo`), sincronização (`suite:sincronizacao`) ou subida (`suite:subida`)."""
    if len(alvos) != 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="alvo",
            recebido=", ".join(a.chave for a in alvos),
            regra=_REGRA_TESTE,
            cura="a régua de suíte aceita exatamente um alvo repositorio:<repo> por chamada",
        )
    alvo = alvos[0]
    raiz = _raiz_do_alvo(alvo)
    regua_chave = regua_casada.chaves[0]
    sha = (alvo.sha or alvo.versao or "").strip()
    opcoes = _montar_opcoes_suite(alvo, sha, ambiente, regua_chave=regua_chave)
    try:
        if regua_chave == "suite:sincronizacao":
            laudo = _executar_laudo_sincronizacao(alvo, raiz, sha, opcoes, ambiente)
        elif regua_chave == "suite:subida":
            paciencia_padrao = resolver_paciencia("subida") or 900.0
            paciencia_efetiva = (
                paciencia_padrao
                if opcoes.prazo_s > paciencia_padrao
                else max(0.01, opcoes.prazo_s * 0.85)
            )
            leitor_subida: Any = (
                ambiente.fichario_lint
                if ambiente.fichario_lint is not None and hasattr(ambiente.fichario_lint, "ler_fichas")
                else _LeitorSubidaBanco(prazo_s=min(30.0, max(1.0, opcoes.prazo_s)))
            )
            arquivos_mudados = _arquivos_mudados_repositorio(alvo, raiz)
            abrange_story = _ler_abrange_da_story(
                alvo.card,
                ambiente,
                prazo_s=opcoes.prazo_s,
            )
            laudo = julgar_guarda_subida(
                raiz,
                alvo=alvo.chave,
                sha=sha or alvo.versao,
                arquivos_mudados=arquivos_mudados,
                abrange=abrange_story,
                leitor=leitor_subida,
                opcoes=opcoes,
                paciencia_s=paciencia_efetiva,
            )
        else:
            chaves_fichas = _selecionar_todas_fichas_repositorio(raiz)
            if not chaves_fichas:
                return VereditoEmitido(
                    versao_contrato=VERSAO_CONTRATO,
                    resultado="nao-sei",
                    constatacao="inconclusivo",
                    modo="enquadrou",
                    quesito=regua_chave,
                    chave=(
                        f"{alvo.chave}@{sha or alvo.versao}|{MOTOR_SUITE_TESTES}"
                        f"@{resolver_versao_servico_real()}|{regua_chave}|{ambiente.ambiente_chave}"
                    ),
                    motor=MOTOR_SUITE_TESTES,
                    itens=(),
                    apontamentos=(
                        Apontamento(
                            item="sem-fichas-de-teste",
                            alvo=alvo.chave,
                            lugar=str(raiz),
                            exigencia="nenhuma ficha de teste encontrada na árvore do repositório",
                            severidade="aviso",
                            cura="declare cabeçalho componente: nos arquivos de teste do repositório",
                        ),
                    ),
                )
            laudo = julgar_laudo(chaves_fichas, raiz, opcoes=opcoes)
    except ErroLaudoSuite as exc:
        _levantar_erro_laudo(exc, alvo)

    return _laudo_para_veredito_suite(laudo, alvo, regua_chave, sha, ambiente)


def _executar_suite(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
) -> VereditoEmitido:
    if len(alvos) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="alvo",
            recebido=", ".join(a.chave for a in alvos),
            regra=_REGRA_TESTE,
            cura="a delegação de dois ou mais testes à suíte aceita um alvo por chamada",
        )
    alvo = alvos[0]
    raiz = _raiz_do_alvo(alvo)
    if ambiente.delegador_suite is None:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="despachar",
            recebido=", ".join(regua_casada.chaves),
            regra=_REGRA_TESTE,
            cura="a delegação de dois ou mais testes à suíte pelo ato despachar entra na story #4455",
        )
    try:
        return ambiente.delegador_suite.despachar_suite(
            regua_casada.chaves,
            raiz,
            alvo=alvo.chave,
            prazo_s=_prazo_efetivo_suite("", ambiente),
        )
    except ErroLaudoSuite as exc:
        recusa = Recusa(
            exc.saida,
            exc.codigo,
            onde="suite-de-testes",
            recebido=", ".join(regua_casada.chaves),
            regra=_REGRA_TESTE,
            cura=exc.detalhe,
        )
        if exc.saida == _SAIDA_INDETERMINAVEL and exc.vereditos_parciais:
            parciais = tuple(_traduzir_veredito_teste(v) for v in exc.vereditos_parciais)
            raise ErroVerificacaoParcial(recusa, parciais) from exc
        raise recusa from exc


def _falhar_ou_parcial(recusa: Recusa, itens: Sequence[VereditoItem], exc: BaseException | None = None) -> None:
    if recusa.saida == _SAIDA_INDETERMINAVEL and itens:
        raise ErroVerificacaoParcial(recusa, tuple(itens)) from exc
    raise recusa from exc


def executar_teste(
    regua_casada: ReguaCasada,
    alvos: Sequence[AlvoVerificado],
    ambiente: AmbienteVerificacao,
) -> VereditoEmitido | tuple[VereditoItem, ...]:
    """Executa uma ficha direto no executor de testes para cada alvo ou delega várias fichas à suíte."""
    if regua_casada.servico != SERVICO_EXECUTOR_TESTES:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="servico",
            recebido=regua_casada.servico,
            regra=_REGRA_TESTE,
            cura=f"serviço '{regua_casada.servico}' não suportado pelo executor de testes",
        )

    if len(regua_casada.reguas) >= _MIN_TESTES_SUITE:
        return _executar_suite(regua_casada, alvos, ambiente)

    regua = regua_casada.reguas[0]
    fim = time.monotonic() + _prazo_efetivo_suite(regua.chave, ambiente)
    itens: list[VereditoItem] = []

    for alvo in alvos:
        resta = fim - time.monotonic()
        if resta <= 0:
            recusa = Recusa(
                _SAIDA_INDETERMINAVEL,
                "tempo-esgotado",
                onde="executor-de-testes",
                recebido=regua.chave,
                regra=_REGRA_TESTE,
                cura=f"prazo esgotado antes de julgar o alvo '{alvo.chave}'",
            )
            _falhar_ou_parcial(recusa, itens)

        raiz = _raiz_do_alvo(alvo)
        opcoes = OpcoesExecucaoTeste(
            alvo=alvo.chave,
            executor_isolado=ambiente.executor_isolado,
            prazo_s=resta,
            ficha_confirmada=True,
            versao_alvo=alvo.versao,
            versao_ficha=regua.versao,
            gravador_contexto=ambiente.gravador_contexto,
            sujeito=ambiente.sujeito,
            sessao=ambiente.sessao,
            ambiente=ambiente.ambiente_chave,
            repositorio=_repositorio_do_alvo(alvo),
        )
        try:
            vt = julgar_ficha(regua.chave, raiz, opcoes=opcoes)
        except ErroExecutorTestes as exc:
            recusa = Recusa(
                exc.saida,
                exc.codigo,
                onde="executor-de-testes",
                recebido=regua.chave,
                regra=_REGRA_TESTE,
                cura=exc.detalhe,
            )
            _falhar_ou_parcial(recusa, itens, exc)

        itens.append(_traduzir_veredito_teste(vt, versao_regua=regua.versao))

    return tuple(itens)


class JulgadorTeste:
    """Adaptador `JulgadorProtocol` para o executor de testes (uma ficha por alvo)."""

    def __init__(self, ambiente: AmbienteVerificacao) -> None:
        self._ambiente = ambiente

    def julgar(self, quesito: QuesitoResolvido, alvo: AlvoColhido) -> ResultadoJulgamento:
        alvo_v = (
            alvo.dados
            if isinstance(alvo.dados, AlvoVerificado)
            else AlvoVerificado(
                chave=alvo.chave_canonica,
                classe=alvo.classe,
                slug=alvo.chave_canonica.split(":", 1)[-1],
                versao=alvo.retrato_colhido,
            )
        )
        regua = ReguaFicha(
            chave=quesito.chave,
            forma=quesito.forma,
            sobre=quesito.trata_de,
            contra_o_que=quesito.contra_o_que,
            garantido_por=quesito.apoia_se_em or SERVICO_EXECUTOR_TESTES,
            versao=quesito.versao,
            itens=quesito.itens,
        )
        rc = ReguaCasada(
            forma=quesito.forma,
            servico=quesito.apoia_se_em or SERVICO_EXECUTOR_TESTES,
            reguas=(regua,),
            contra_o_que=quesito.contra_o_que,
        )
        res = executar_teste(rc, (alvo_v,), self._ambiente)
        if isinstance(res, VereditoEmitido):
            abst = ("inconclusivo",) if res.resultado == "nao-sei" else ()
            return ResultadoJulgamento(
                servico=res.motor or SERVICO_EXECUTOR_TESTES,
                versao_servico=resolver_versao_servico_real(),
                apontamentos=res.apontamentos,
                abstencoes_bloqueantes=abst,
                marca_catraca=res.marca_catraca,
            )
        primeiro = res[0]
        abst = tuple(primeiro.nao_julgados) or ("inconclusivo",) if primeiro.resultado == "nao-sei" else ()
        return ResultadoJulgamento(
            servico=primeiro.motor or SERVICO_EXECUTOR_TESTES,
            versao_servico=resolver_versao_servico_real(primeiro.versao_servico),
            apontamentos=primeiro.apontamentos,
            nao_julgados=tuple(NaoJulgado(item=nj) for nj in primeiro.nao_julgados),
            abstencoes_bloqueantes=abst,
            marca_catraca=primeiro.marca_catraca,
        )
