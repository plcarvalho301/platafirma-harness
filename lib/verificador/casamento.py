"""casamento — resolução declarativa do quesito na Olaria e registro de julgadores (card #4941).

Lê `trata-de`, `contra-o-que`, `apoia-se-em`, `verifica` e `versao` direto da ficha do
quesito na Olaria, despachando pelo registro declarativo de serviços julgadores sem exigir
edição de listas fixas no núcleo para cadastrar uma verificação nova.
Preserva o roteamento dinâmico de gabaritos de prosa (#4939) e fallbacks mínimos de
emergência quando `casa-db` está fora do ar durante a migração expandir-e-contrair.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace

from cliente_io.leitor import sanitizar_recebido
from cliente_io.recusa import Recusa

from .tipos import (
    CHAVE_FIGURA_INLINE,
    CLASSE_PROSA_INLINE,
    CLASSES_ONTOLOGIA_CASA,
    CLASSES_PRODUCAO_ACERVO,
    CLASSES_PRODUCAO_HOST,
    CLASSES_PRODUCAO_OPS,
    CLASSES_PRODUCAO_SEG,
    CLASSES_PRODUCAO_SEG_DECLARADO,
    CLASSES_PROSA_ALVO,
    CLASSES_VISUAL,
    FORMAS_ITENS,
    GABARITOS_ONTOLOGIA,
    MOTOR_SUITE_TESTES,
    PREFIXOS_REGUA_ITENS,
    REGUA_ACERVO,
    REGUA_ALCANCE,
    REGUA_ANTIPADROES_ACERVO,
    REGUA_CONFERIR_DIAGRAMAS,
    REGUA_COPIA,
    REGUA_DECLARADO,
    REGUA_DECLARADO_LEGADA,
    REGUAS_DECLARADO,
    REGUA_MARCAS_PT_BR,
    REGUA_PDP,
    REGUA_PROSA_REGISTRO,
    REGUA_SESSAO_ORFA,
    REGUAS_PADRAO_ACERVO,
    REGUAS_PADRAO_SEG,
    REGUAS_SUITE_CANONICAS,
    SERVICO_ACERVO,
    SERVICO_EXECUTOR_TESTES,
    SERVICO_LINT,
    SERVICO_OLARIA,
    SERVICO_OPS,
    SERVICO_SEG,
    SERVICO_VISUAL,
    SLUGS_GABARITO_PROSA_NOMINAIS,
    SLUGS_LINT_DETECTORES_EXTRA,
    AlvoVerificado,
    JulgadorProtocol,
    LeitorFichario,
    PedidoVerificacao,
    QuesitoResolvido,
    ReguaCasada,
    ReguaFicha,
    eh_chave_regua_codigo,
)

_REGRA_CASAMENTO = "ato:verificar §Como o pedido atravessa os sete passos e como o estado vive?"
_REGRA_UNIDADE = "ato:verificar §Qual é a forma e a regra de unidade da chamada?"
_CHAVE_COBERTURA = "gabarito:cobertura"
_CLASSES_PROMOCAO_COBERTURA = frozenset({"stack", "servico"})
_CLASSES_PRODUCAO = CLASSES_PRODUCAO_OPS | CLASSES_PRODUCAO_HOST
_CLASSES_EM_REPOSITORIO = frozenset({"repositorio", "componente", "servico", "stack", "tela"})
_CLASSES_GABARITO_EM_REPOSITORIO = frozenset({"repositorio", "componente", "card", "figura", "tela", "verbo"})

SERVICOS_JULGADORES_CONHECIDOS = frozenset(
    {
        SERVICO_LINT,
        SERVICO_EXECUTOR_TESTES,
        SERVICO_OPS,
        SERVICO_SEG,
        SERVICO_OLARIA,
        SERVICO_ACERVO,
        SERVICO_VISUAL,
    }
)


class RegistroJulgadores(Mapping[str, JulgadorProtocol]):
    """Registro declarativo que liga a chave `apoia-se-em` da ficha ao serviço julgador."""

    def __init__(self, iniciais: Mapping[str, JulgadorProtocol] | None = None) -> None:
        self._por_servico: dict[str, JulgadorProtocol] = dict(iniciais or {})

    def registrar(self, servico: str, julgador: JulgadorProtocol) -> None:
        chave = servico.strip()
        if not chave:
            raise ValueError("chave de serviço julgador não pode ser vazia")
        self._por_servico[chave] = julgador

    def obter(self, servico: str | None) -> JulgadorProtocol | None:
        if not servico:
            return None
        return self._por_servico.get(servico.strip())

    def servicos(self) -> tuple[str, ...]:
        return tuple(sorted(self._por_servico))

    def exigir(self, servico: str | None, *, recebido: str) -> JulgadorProtocol:
        julgador = self.obter(servico)
        if julgador is None:
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="executor",
                recebido=sanitizar_recebido(recebido),
                regra=_REGRA_CASAMENTO,
                cura=f"serviço '{servico or '(vazio)'}' não possui julgador registrado em apoia-se-em",
            )
        return julgador

    def __getitem__(self, servico: str) -> JulgadorProtocol:
        return self._por_servico[servico.strip()]

    def __iter__(self) -> Iterator[str]:
        return iter(self._por_servico)

    def __len__(self) -> int:
        return len(self._por_servico)

    def __contains__(self, servico: object) -> bool:
        if not isinstance(servico, str):
            return False
        return servico.strip() in self._por_servico


def registro_julgadores_de(
    julgadores: Mapping[str, JulgadorProtocol] | RegistroJulgadores | None,
) -> RegistroJulgadores:
    """Normaliza um mapa ou registro de julgadores em `RegistroJulgadores`."""
    if isinstance(julgadores, RegistroJulgadores):
        return julgadores
    return RegistroJulgadores(julgadores)


def _ficha_offline(
    chave: str,
    *,
    trata_de: tuple[str, ...],
    contra_o_que: str,
    apoia_se_em: str,
    forma: str = "gabarito",
) -> ReguaFicha:
    return ReguaFicha(
        chave=chave,
        forma=forma,
        sobre=trata_de,
        contra_o_que=contra_o_que,
        garantido_por=apoia_se_em,
        versao="1",
    )


_FALLBACK_OFFLINE_SEG: dict[str, ReguaFicha] = {
    REGUA_ALCANCE: _ficha_offline(
        REGUA_ALCANCE, trata_de=("shape:alcance",), contra_o_que="producao", apoia_se_em=SERVICO_SEG
    ),
    REGUA_PDP: _ficha_offline(
        REGUA_PDP, trata_de=("shape:pdp",), contra_o_que="producao", apoia_se_em=SERVICO_SEG
    ),
    REGUA_SESSAO_ORFA: _ficha_offline(
        REGUA_SESSAO_ORFA, trata_de=("shape:sessao-orfa",), contra_o_que="producao", apoia_se_em=SERVICO_SEG
    ),
    REGUA_DECLARADO: _ficha_offline(
        REGUA_DECLARADO,
        trata_de=tuple(f"shape:{c}" for c in sorted(CLASSES_PRODUCAO_SEG_DECLARADO)),
        contra_o_que="producao",
        apoia_se_em=SERVICO_SEG,
        forma="checklist",
    ),
    REGUA_DECLARADO_LEGADA: _ficha_offline(
        REGUA_DECLARADO_LEGADA,
        trata_de=tuple(f"shape:{c}" for c in sorted(CLASSES_PRODUCAO_SEG_DECLARADO)),
        contra_o_que="producao",
        apoia_se_em=SERVICO_SEG,
        forma="gabarito",
    ),
}

_FALLBACK_OFFLINE_ACERVO: dict[str, ReguaFicha] = {
    REGUA_ACERVO: _ficha_offline(
        REGUA_ACERVO, trata_de=("shape:acervo",), contra_o_que="producao", apoia_se_em=SERVICO_ACERVO
    ),
    REGUA_COPIA: _ficha_offline(
        REGUA_COPIA, trata_de=("shape:copia",), contra_o_que="producao", apoia_se_em=SERVICO_ACERVO
    ),
    REGUA_ANTIPADROES_ACERVO: _ficha_offline(
        REGUA_ANTIPADROES_ACERVO,
        trata_de=("shape:acervo", "shape:obra"),
        contra_o_que="construcao",
        apoia_se_em=SERVICO_LINT,
    ),
}

_FALLBACK_OFFLINE_CASA: dict[str, ReguaFicha] = {
    **{
        chave: _ficha_offline(
            chave,
            trata_de=tuple(f"shape:{c}" for c in sorted(CLASSES_ONTOLOGIA_CASA)),
            contra_o_que="construcao",
            apoia_se_em=SERVICO_OLARIA,
        )
        for chave in GABARITOS_ONTOLOGIA
    },
    REGUA_MARCAS_PT_BR: _ficha_offline(
        REGUA_MARCAS_PT_BR, trata_de=(), contra_o_que="construcao", apoia_se_em=SERVICO_LINT
    ),
    REGUA_PROSA_REGISTRO: _ficha_offline(
        REGUA_PROSA_REGISTRO, trata_de=(), contra_o_que="construcao", apoia_se_em=SERVICO_LINT
    ),
    REGUA_CONFERIR_DIAGRAMAS: _ficha_offline(
        REGUA_CONFERIR_DIAGRAMAS,
        trata_de=("shape:figura", "shape:diagrama", "shape:tela"),
        contra_o_que="construcao",
        apoia_se_em=SERVICO_VISUAL,
    ),
}

_FALLBACK_OFFLINE_OPS_DECLARADO = _ficha_offline(
    REGUA_DECLARADO,
    trata_de=tuple(f"shape:{c}" for c in sorted(_CLASSES_PRODUCAO)),
    contra_o_que="producao",
    apoia_se_em=SERVICO_OPS,
    forma="checklist",
)

_FALLBACK_OFFLINE_OPS_DECLARADO_LEGADO = _ficha_offline(
    REGUA_DECLARADO_LEGADA,
    trata_de=tuple(f"shape:{c}" for c in sorted(_CLASSES_PRODUCAO)),
    contra_o_que="producao",
    apoia_se_em=SERVICO_OPS,
    forma="gabarito",
)


def regua_fallback_lint_extra(chave: str) -> ReguaFicha | None:
    """Fallback de emergência quando `casa-db` está fora para os detectores estáticos de lint."""
    if not chave.startswith(PREFIXOS_REGUA_ITENS):
        return None
    prefixo, resto = chave.split(":", 1)
    slug = resto.strip()
    if slug not in SLUGS_LINT_DETECTORES_EXTRA:
        return None
    return _ficha_offline(
        chave,
        trata_de=("repositorio", "componente"),
        contra_o_que="construcao",
        apoia_se_em=SERVICO_LINT,
        forma=prefixo,
    )


def reguas_tem_fallback_construcao(chaves: Sequence[str]) -> bool:
    """Informa se todas as réguas explícitas possuem fallback offline no plano construção."""
    return bool(chaves) and all(
        c in REGUAS_SUITE_CANONICAS or regua_fallback_lint_extra(c) is not None
        for c in chaves
    )


def reguas_tem_fallback_acervo_construcao(chaves: Sequence[str], classe_alvo: str) -> bool:
    """Informa se a verificação estática do acervo possui fallback offline quando `casa-db` está fora."""
    if not chaves:
        return classe_alvo == "obra"
    return all(c == REGUA_ANTIPADROES_ACERVO for c in chaves)


def reguas_tem_fallback_prosa(chaves: Sequence[str]) -> bool:
    """Informa se a verificação de prosa possui fallback offline quando `casa-db` está fora."""
    return (not chaves) or all(c in (REGUA_MARCAS_PT_BR, REGUA_PROSA_REGISTRO) for c in chaves)


class _FicharioConstrucaoOffline:
    """Leitor mínimo local usado apenas quando `casa-db` está indisponível."""

    def ler_regua(self, _chave: str) -> ReguaFicha | None:
        return None

    def reguas_padrao(self, _classe: str) -> tuple[str, ...]:
        return ()

    def reguas_candidatas(self, _classe: str) -> tuple[str, ...]:
        return ()

    def classes_do_nivel_card(self, _nivel: str) -> tuple[str, ...]:
        return ()

    def ler_alvo(self, _chave: str) -> AlvoVerificado | None:
        return None

    def linhagem_compativel(self, classe_alvo: str, sobre: Sequence[str]) -> bool:
        alvo = classe_alvo.removeprefix("shape:").strip()
        return any(s.removeprefix("shape:").strip() == alvo for s in sobre)


def eh_chave_regua_prosa(chave: str) -> bool:
    """Reconhece chaves de régua de prosa pelo slug canônico."""
    if not chave.startswith(PREFIXOS_REGUA_ITENS):
        return False
    slug = chave.split(":", 1)[1].strip()
    return slug in SLUGS_GABARITO_PROSA_NOMINAIS or slug.startswith("prosa-")


def _expandir_regua_prosa_registro(chaves: list[str], pedido: PedidoVerificacao) -> list[str]:
    del pedido
    return chaves


def _eh_regua_prosa_casa(regua: ReguaFicha) -> bool:
    """Reconhece régua de construção apoiada em `servico:verbos:lint` pelo contrato da ficha (#4939)."""
    return (
        regua.forma in FORMAS_ITENS
        and regua.contra_o_que == "construcao"
        and regua.apoia_se_em == SERVICO_LINT
    )


def _adaptar_ficha_verbo(
    ficha: ReguaFicha,
    pedido: PedidoVerificacao,
    classe_alvo: str,
    *,
    eh_seg_prod: bool,
) -> ReguaFicha:
    if eh_seg_prod and ficha.contra_o_que == "producao" and classe_alvo in CLASSES_PRODUCAO_SEG:
        if ficha.apoia_se_em is None or ficha.chave in _FALLBACK_OFFLINE_SEG:
            return replace(ficha, garantido_por=SERVICO_SEG)
        return ficha
    if ficha.chave == REGUA_ANTIPADROES_ACERVO and ficha.apoia_se_em is None:
        return replace(ficha, contra_o_que="construcao", garantido_por=SERVICO_LINT)
    if ficha.chave in (REGUA_ACERVO, REGUA_COPIA) and (
        ficha.apoia_se_em != SERVICO_ACERVO or ficha.contra_o_que != "producao"
    ):
        return replace(ficha, contra_o_que="producao", garantido_por=SERVICO_ACERVO)
    if (
        ficha.chave == REGUA_CONFERIR_DIAGRAMAS
        and classe_alvo in CLASSES_VISUAL
        and (ficha.apoia_se_em != SERVICO_VISUAL or ficha.contra_o_que != "construcao")
    ):
        return replace(ficha, contra_o_que="construcao", garantido_por=SERVICO_VISUAL)
    return ficha


def _coletar_reguas_padrao(
    classes: Sequence[str], fichario: LeitorFichario
) -> list[str]:
    padroes: list[str] = []
    vistos: set[str] = set()
    for cls in classes:
        for reg in fichario.reguas_padrao(cls):
            if reg not in vistos:
                vistos.add(reg)
                padroes.append(reg)
    return padroes


def _recusa_sem_regua_padrao(
    pedido: PedidoVerificacao,
    classes: Sequence[str],
    fichario: LeitorFichario,
) -> Recusa:
    alvo_ref = pedido.alvo or (pedido.alvos[0] if pedido.alvos else "<alvo>")
    candidatas_set: set[str] = set()
    for cls in classes:
        candidatas_set.update(fichario.reguas_candidatas(cls))
    candidatas = sorted(candidatas_set)
    rotulo = ", ".join(classes)
    if candidatas:
        proximo = f"{pedido.verbo} verificar {alvo_ref} --regua " + " | ".join(candidatas)
        cura = (
            f"a classe '{rotulo}' não declara quesito padrão (verifica-se-por); "
            "escolha uma das réguas candidatas com --regua"
        )
    else:
        proximo = f"{pedido.verbo} verificar {alvo_ref} --regua gabarito:<slug>"
        cura = f"a classe '{rotulo}' não declara quesito padrão; informe --regua <chave>"
    return Recusa(
        2,
        "regua-incompativel",
        onde="regua",
        recebido=sanitizar_recebido(rotulo),
        regra=_REGRA_CASAMENTO,
        cura=cura,
        proximo=proximo,
    )


def _resolver_chaves_regua(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    fichario: LeitorFichario,
    *,
    eh_seg_prod: bool,
    classes_alvos: Sequence[str] = (),
) -> list[str]:
    if pedido.reguas:
        return _expandir_regua_prosa_registro(list(pedido.reguas), pedido)
    if pedido.quesito:
        return _expandir_regua_prosa_registro([pedido.quesito], pedido)
    if pedido.verbo == "casa" and (
        classe_alvo == CLASSE_PROSA_INLINE
        or pedido.densidade
        or pedido.intento
        or pedido.lingua
    ):
        return [REGUA_MARCAS_PT_BR]
    classes_consulta = tuple(dict.fromkeys(classes_alvos)) if classes_alvos else (classe_alvo,)
    padroes = _coletar_reguas_padrao(classes_consulta, fichario)
    if padroes:
        return _expandir_regua_prosa_registro(padroes, pedido)
    if eh_seg_prod and classe_alvo in REGUAS_PADRAO_SEG:
        return [REGUAS_PADRAO_SEG[classe_alvo]]
    if pedido.verbo == "casa" and pedido.alvo == CHAVE_FIGURA_INLINE:
        return [REGUA_CONFERIR_DIAGRAMAS]
    if pedido.verbo == "acervo" and classe_alvo in REGUAS_PADRAO_ACERVO:
        return [REGUAS_PADRAO_ACERVO[classe_alvo]]
    if pedido.verbo == "casa" and classe_alvo != CLASSE_PROSA_INLINE:
        return list(GABARITOS_ONTOLOGIA)
    if classe_alvo in CLASSES_PRODUCAO_HOST or (
        pedido.verbo == "ops" and classe_alvo in _CLASSES_PRODUCAO
    ):
        return [REGUA_DECLARADO]
    raise _recusa_sem_regua_padrao(pedido, classes_consulta, fichario)


def _resolver_fallback_offline(
    chave: str,
    pedido: PedidoVerificacao,
    classe_alvo: str,
    *,
    eh_seg_prod: bool,
) -> ReguaFicha | None:
    if eh_seg_prod and chave in _FALLBACK_OFFLINE_SEG:
        return _FALLBACK_OFFLINE_SEG[chave]
    if pedido.verbo == "acervo" and chave in _FALLBACK_OFFLINE_ACERVO:
        return _FALLBACK_OFFLINE_ACERVO[chave]
    if pedido.verbo == "casa" and chave in _FALLBACK_OFFLINE_CASA:
        return _FALLBACK_OFFLINE_CASA[chave]
    if chave == REGUA_CONFERIR_DIAGRAMAS and classe_alvo in CLASSES_VISUAL:
        return _FALLBACK_OFFLINE_CASA[REGUA_CONFERIR_DIAGRAMAS]
    if chave in REGUAS_DECLARADO and (
        classe_alvo in CLASSES_PRODUCAO_HOST
        or (pedido.verbo == "ops" and classe_alvo in _CLASSES_PRODUCAO)
    ):
        return (
            _FALLBACK_OFFLINE_OPS_DECLARADO
            if chave == REGUA_DECLARADO
            else _FALLBACK_OFFLINE_OPS_DECLARADO_LEGADO
        )
    return regua_fallback_lint_extra(chave)


def _carregar_reguas(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    fichario: LeitorFichario,
    *,
    classes_alvos: Sequence[str] = (),
) -> list[ReguaFicha]:
    eh_seg_prod = pedido.verbo == "seg" and classe_alvo in CLASSES_PRODUCAO_SEG
    chaves = _resolver_chaves_regua(
        pedido,
        classe_alvo,
        fichario,
        eh_seg_prod=eh_seg_prod,
        classes_alvos=classes_alvos,
    )

    reguas: list[ReguaFicha] = []
    for chave in chaves:
        if chave in REGUAS_SUITE_CANONICAS:
            reguas.append(
                _ficha_offline(
                    chave,
                    trata_de=("repositorio",),
                    contra_o_que="construcao",
                    apoia_se_em=MOTOR_SUITE_TESTES,
                    forma="suite",
                )
            )
            continue
        ficha = fichario.ler_regua(chave)
        if ficha is None and chave in REGUAS_DECLARADO:
            alternativa = REGUA_DECLARADO_LEGADA if chave == REGUA_DECLARADO else REGUA_DECLARADO
            ficha = fichario.ler_regua(alternativa)
        if ficha is None:
            ficha = _resolver_fallback_offline(
                chave, pedido, classe_alvo, eh_seg_prod=eh_seg_prod
            )
        if ficha is None:
            classe_regua = chave.split(":", 1)[0] if ":" in chave else "gabarito"
            raise Recusa(
                1,
                "regua-inexistente",
                onde="regua",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_CASAMENTO,
                cura=f"o quesito '{chave}' não existe no fichário",
                proximo=f"busca consultar --classe {classe_regua}",
            )
        reguas.append(_adaptar_ficha_verbo(ficha, pedido, classe_alvo, eh_seg_prod=eh_seg_prod))
    return reguas


def _normalizar_trata_de(trata_de: Sequence[str]) -> tuple[str, ...]:
    return tuple(
        s.split(":", 1)[1]
        if s.startswith(("classe:", "shape:"))
        else (s.split(":", 1)[0] if ":" in s else s)
        for s in trata_de
    )


def _prosa_inline_compativel(regua: ReguaFicha, fichario: LeitorFichario) -> bool:
    if not (
        regua.forma in FORMAS_ITENS
        and regua.contra_o_que == "construcao"
        and (regua.apoia_se_em is None or regua.apoia_se_em == SERVICO_LINT)
    ):
        return False
    if not regua.trata_de:
        return True
    classes_alvo_ficha = _normalizar_trata_de(regua.trata_de)
    return (
        CLASSE_PROSA_INLINE in classes_alvo_ficha
        or fichario.linhagem_compativel(CLASSE_PROSA_INLINE, regua.trata_de)
        or fichario.linhagem_compativel(CLASSE_PROSA_INLINE, classes_alvo_ficha)
    )


def _regua_compativel_com_alvo(
    classe_alvo: str,
    regua: ReguaFicha,
    fichario: LeitorFichario,
    *,
    verbo: str = "",
) -> bool:
    if classe_alvo == CLASSE_PROSA_INLINE:
        return _prosa_inline_compativel(regua, fichario)
    if regua.chave in GABARITOS_ONTOLOGIA and (
        verbo == "casa" or regua.apoia_se_em == SERVICO_OLARIA
    ):
        return True
    if not regua.trata_de:
        if _eh_regua_prosa_casa(regua) and (classe_alvo in CLASSES_PROSA_ALVO or verbo == "casa"):
            return True
        return True
    if fichario.linhagem_compativel(classe_alvo, regua.trata_de):
        return True
    classes_alvo_ficha = _normalizar_trata_de(regua.trata_de)
    if classe_alvo in classes_alvo_ficha:
        return True
    if fichario.linhagem_compativel(classe_alvo, classes_alvo_ficha):
        return True
    if regua.contra_o_que == "producao":
        if classe_alvo in CLASSES_PRODUCAO_SEG_DECLARADO and regua.chave in REGUAS_DECLARADO:
            return True
        return (
            classe_alvo in _CLASSES_PRODUCAO
            and regua.chave in REGUAS_DECLARADO
            and any(c in _CLASSES_PRODUCAO for c in classes_alvo_ficha)
        )
    if regua.contra_o_que == "externo":
        return True
    if regua.contra_o_que != "construcao":
        return False
    if classe_alvo == "repositorio":
        permitidas = _CLASSES_EM_REPOSITORIO if regua.forma == "teste" else _CLASSES_GABARITO_EM_REPOSITORIO
        return any(c in permitidas for c in classes_alvo_ficha)
    return (
        classe_alvo == "release"
        and regua.chave == _CHAVE_COBERTURA
        and any(c in _CLASSES_PROMOCAO_COBERTURA for c in classes_alvo_ficha)
    )


def _validar_unidade_e_compatibilidade(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    reguas: list[ReguaFicha],
    fichario: LeitorFichario,
    *,
    classes_alvos: Sequence[str] = (),
) -> tuple[str, str]:
    alvo_ref = pedido.alvo or (pedido.alvos[0] if pedido.alvos else "<alvo>")
    familias = {"itens" if r.forma in FORMAS_ITENS else r.forma for r in reguas}
    if len(familias) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=sanitizar_recebido(", ".join(r.chave for r in reguas)),
            regra=_REGRA_UNIDADE,
            cura="não misture formas de fecho distintas (gabarito/checklist, teste, bateria, regra-direta) na mesma chamada",
            proximo=f"{pedido.verbo} verificar {alvo_ref} --regua {reguas[0].chave}",
        )
    forma = reguas[0].forma

    if forma in ("bateria", "suite") and len(reguas) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=sanitizar_recebido(", ".join(r.chave for r in reguas)),
            regra=_REGRA_UNIDADE,
            cura=f"não é permitido repetir réguas de {forma} distintas na mesma chamada",
            proximo=f"{pedido.verbo} verificar {alvo_ref} --regua {reguas[0].chave}",
        )

    planos = {r.contra_o_que for r in reguas}
    if len(planos) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=sanitizar_recebido(", ".join(r.chave for r in reguas)),
            regra=_REGRA_CASAMENTO,
            cura="todas as réguas da chamada devem operar sobre o mesmo plano (construcao, producao ou externo)",
            proximo=f"{pedido.verbo} verificar {alvo_ref} --regua {reguas[0].chave}",
        )
    plano = next(iter(planos))

    classes_checar = tuple(dict.fromkeys(classes_alvos)) if classes_alvos else (classe_alvo,)
    for regua in reguas:
        if not any(
            _regua_compativel_com_alvo(cls, regua, fichario, verbo=pedido.verbo)
            for cls in classes_checar
        ):
            alvo_rot = ", ".join(classes_checar)
            if regua.trata_de:
                cura_incomp = f"o quesito '{regua.chave}' declara trata-de {', '.join(regua.trata_de)}, incompatível com '{alvo_rot}'"
            else:
                cura_incomp = (
                    f"o quesito '{regua.chave}' ({regua.forma}, plano {regua.contra_o_que}, "
                    f"serviço {regua.apoia_se_em or 'não declarado'}) não é compatível com '{alvo_rot}'"
                )
            raise Recusa(
                2,
                "regua-incompativel",
                onde="regua",
                recebido=sanitizar_recebido(f"{alvo_rot} × {regua.chave}"),
                regra=_REGRA_CASAMENTO,
                cura=cura_incomp,
                proximo=f"busca ler {regua.chave}",
            )

    return forma, plano


def _servico_producao_padrao(classe_alvo: str) -> str:
    if classe_alvo in CLASSES_PRODUCAO_SEG:
        return SERVICO_SEG
    if classe_alvo in CLASSES_PRODUCAO_ACERVO:
        return SERVICO_ACERVO
    return SERVICO_OPS


def _resolver_servico(
    reguas: list[ReguaFicha],
    forma: str,
    plano: str,
    *,
    classe_alvo: str = "",
) -> str:
    if plano == "producao":
        padrao_serv = _servico_producao_padrao(classe_alvo)
        servicos_prod = {r.apoia_se_em or padrao_serv for r in reguas}
        if len(servicos_prod) > 1:
            raise Recusa(
                2,
                "regua-incompativel",
                onde="regua",
                recebido=sanitizar_recebido(", ".join(sorted(servicos_prod))),
                regra=_REGRA_UNIDADE,
                cura="não é permitido combinar réguas de serviços distintos na mesma chamada",
                proximo=f"busca ler {reguas[0].chave}",
            )
        return next(iter(servicos_prod))
    if forma == "suite":
        return MOTOR_SUITE_TESTES
    if classe_alvo == "release" and len(reguas) == 1 and reguas[0].chave == _CHAVE_COBERTURA:
        return MOTOR_SUITE_TESTES
    if forma == "teste":
        servicos = {r.apoia_se_em or SERVICO_EXECUTOR_TESTES for r in reguas}
    elif forma == "regra-direta":
        servicos = {r.apoia_se_em or SERVICO_OLARIA for r in reguas}
    else:
        _validar_servicos_deterministicos(reguas, forma, plano, classe_alvo=classe_alvo)
        servicos = {r.apoia_se_em for r in reguas if r.apoia_se_em}

    if len(servicos) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=sanitizar_recebido(", ".join(sorted(servicos))),
            regra=_REGRA_UNIDADE,
            cura="não é permitido combinar réguas de serviços distintos na mesma chamada",
            proximo=f"busca ler {reguas[0].chave}",
        )
    return next(iter(servicos))


def resolver_quesito(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    fichario: LeitorFichario,
) -> QuesitoResolvido:
    """Passo 2+3 declarativo: resolve um único `QuesitoResolvido` no vocabulário da Olaria."""
    casada = casar_regua(pedido, classe_alvo, fichario)
    if len(casada.reguas) != 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=sanitizar_recebido(", ".join(casada.chaves)),
            regra=_REGRA_UNIDADE,
            cura="a chamada singular exige exatamente um quesito resolvido",
            proximo=f"{pedido.verbo} verificar {pedido.alvo} --regua {casada.chaves[0]}",
        )
    ficha = casada.reguas[0]
    base = ficha.como_quesito_resolvido()
    if base.apoia_se_em is None and casada.servico:
        return replace(base, apoia_se_em=casada.servico)
    return base


def _casar_seg_producao_offline(
    pedido: PedidoVerificacao,
    classe_alvo: str,
) -> ReguaCasada:
    chaves = pedido.reguas or (REGUAS_PADRAO_SEG[classe_alvo],)
    reguas_seg: list[ReguaFicha] = []
    for chave in chaves:
        ficha = _FALLBACK_OFFLINE_SEG.get(chave)
        if ficha is None:
            eh_itens = chave.startswith(PREFIXOS_REGUA_ITENS)
            raise Recusa(
                1 if eh_itens else 2,
                "regua-inexistente" if eh_itens else "regua-incompativel",
                onde="regua",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_CASAMENTO,
                cura=f"com o banco fora, o quesito '{chave}' não possui fallback local de segurança",
                proximo=f"seg verificar {pedido.alvo} --regua {REGUAS_PADRAO_SEG[classe_alvo]}",
            )
        alvos_ficha = {s.removeprefix("shape:").strip() for s in ficha.trata_de}
        if classe_alvo not in alvos_ficha:
            raise Recusa(
                2,
                "regua-incompativel",
                onde="regua",
                recebido=sanitizar_recebido(f"{classe_alvo} × {chave}"),
                regra=_REGRA_CASAMENTO,
                cura=f"o quesito '{chave}' se aplica a {', '.join(ficha.trata_de)}, não a '{classe_alvo}'",
                proximo=f"seg verificar {pedido.alvo} --regua {REGUAS_PADRAO_SEG[classe_alvo]}",
            )
        reguas_seg.append(ficha)
    return ReguaCasada(
        forma=reguas_seg[0].forma,
        servico=SERVICO_SEG,
        reguas=tuple(reguas_seg),
        contra_o_que="producao",
    )


def _casar_acervo_producao_offline(
    pedido: PedidoVerificacao,
    classe_alvo: str,
) -> ReguaCasada:
    padrao = REGUAS_PADRAO_ACERVO[classe_alvo]
    chaves = pedido.reguas or (padrao,)
    reguas_acervo: list[ReguaFicha] = []
    for chave in chaves:
        ficha = _FALLBACK_OFFLINE_ACERVO.get(chave)
        if ficha is None or ficha.contra_o_que != "producao":
            eh_itens = chave.startswith(PREFIXOS_REGUA_ITENS)
            raise Recusa(
                1 if eh_itens else 2,
                "regua-inexistente" if eh_itens else "regua-incompativel",
                onde="regua",
                recebido=sanitizar_recebido(chave),
                regra=_REGRA_CASAMENTO,
                cura=f"com o banco fora, o quesito '{chave}' não possui fallback local de produção do acervo",
                proximo=f"acervo verificar {pedido.alvo} --regua {padrao}",
            )
        if classe_alvo not in _normalizar_trata_de(ficha.trata_de):
            raise Recusa(
                2,
                "regua-incompativel",
                onde="regua",
                recebido=sanitizar_recebido(f"{classe_alvo} × {chave}"),
                regra=_REGRA_CASAMENTO,
                cura=f"o quesito '{chave}' não se aplica à classe '{classe_alvo}'",
                proximo=f"acervo verificar {pedido.alvo} --regua {padrao}",
            )
        reguas_acervo.append(ficha)
    return ReguaCasada(
        forma=reguas_acervo[0].forma,
        servico=SERVICO_ACERVO,
        reguas=tuple(reguas_acervo),
        contra_o_que="producao",
    )


def casar_regua_producao_offline(
    pedido: PedidoVerificacao,
    classe_alvo: str,
) -> ReguaCasada:
    """Resolve réguas canônicas de produção por definição local quando `casa-db` está fora."""
    if pedido.verbo == "seg" and classe_alvo in CLASSES_PRODUCAO_SEG:
        return _casar_seg_producao_offline(pedido, classe_alvo)
    if pedido.verbo == "acervo" and classe_alvo in CLASSES_PRODUCAO_ACERVO:
        return _casar_acervo_producao_offline(pedido, classe_alvo)
    chaves = pedido.reguas or (REGUA_DECLARADO,)
    if any(ch not in REGUAS_DECLARADO for ch in chaves):
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=sanitizar_recebido(", ".join(chaves)),
            regra=_REGRA_CASAMENTO,
            cura=f"com o banco fora, apenas {REGUA_DECLARADO} possui fallback local de produção",
            proximo=f"{pedido.verbo} verificar instancia {pedido.alvo} --regua declarado",
        )
    ficha = (
        _FALLBACK_OFFLINE_OPS_DECLARADO
        if chaves[0] == REGUA_DECLARADO
        else _FALLBACK_OFFLINE_OPS_DECLARADO_LEGADO
    )
    if classe_alvo not in _CLASSES_PRODUCAO:
        classes_txt = ", ".join(sorted(_CLASSES_PRODUCAO))
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=sanitizar_recebido(f"{classe_alvo} × {ficha.chave}"),
            regra=_REGRA_CASAMENTO,
            cura=f"o quesito '{ficha.chave}' se aplica às classes de produção ({classes_txt}), não a '{classe_alvo}'",
            proximo=f"busca ler {ficha.chave}",
        )
    return ReguaCasada(
        forma=ficha.forma,
        servico=SERVICO_OPS,
        reguas=(ficha,),
        contra_o_que="producao",
    )


def _resolver_servico_regua(
    regua: ReguaFicha,
    forma: str,
    plano: str,
    *,
    classe_alvo: str = "",
) -> str:
    if plano == "producao":
        return regua.apoia_se_em or _servico_producao_padrao(classe_alvo)
    if forma == "suite" or (classe_alvo == "release" and regua.chave == _CHAVE_COBERTURA):
        return MOTOR_SUITE_TESTES
    if forma == "teste":
        return regua.apoia_se_em or SERVICO_EXECUTOR_TESTES
    if forma == "regra-direta":
        return regua.apoia_se_em or SERVICO_OLARIA
    if regua.apoia_se_em:
        return regua.apoia_se_em
    raise Recusa(
        5,
        "sem-motor-deterministico",
        onde="regua",
        recebido=sanitizar_recebido(regua.chave),
        regra=_REGRA_CASAMENTO,
        cura="quesito sem apoia-se-em determinístico exige julgamento pela persona ou juiz por modelo",
        proximo=f"busca ler {regua.chave}",
    )


def _validar_servicos_deterministicos(
    reguas: Sequence[ReguaFicha],
    forma: str,
    plano: str,
    *,
    classe_alvo: str = "",
) -> None:
    if plano == "producao" or forma in ("suite", "teste", "regra-direta"):
        return
    sem_servico = [
        r
        for r in reguas
        if not r.apoia_se_em and not (classe_alvo == "release" and r.chave == _CHAVE_COBERTURA)
    ]
    if sem_servico:
        chaves = ", ".join(r.chave for r in sem_servico)
        raise Recusa(
            5,
            "sem-motor-deterministico",
            onde="regua",
            recebido=sanitizar_recebido(chaves),
            regra=_REGRA_CASAMENTO,
            cura="quesito sem apoia-se-em determinístico exige julgamento pela persona ou juiz por modelo",
            proximo=f"busca ler {sem_servico[0].chave}",
        )


def _decompor_regua_casada(casada: ReguaCasada) -> tuple[ReguaCasada, ...]:
    return tuple(
        ReguaCasada(
            forma=r.forma,
            servico=r.apoia_se_em or casada.servico,
            reguas=(r,),
            contra_o_que=casada.contra_o_que,
        )
        for r in casada.reguas
    )


def casar_reguas_producao_offline(
    pedido: PedidoVerificacao,
    classe_alvo: str,
) -> tuple[ReguaCasada, ...]:
    """Resolve réguas canônicas de produção por definição local, uma `ReguaCasada` por quesito."""
    return _decompor_regua_casada(casar_regua_producao_offline(pedido, classe_alvo))


def casar_regua_construcao_offline(
    pedido: PedidoVerificacao,
    classe_alvo: str,
) -> tuple[ReguaCasada, LeitorFichario]:
    """Resolve réguas estáticas com fallback local quando `casa-db` está fora."""
    fichario = _FicharioConstrucaoOffline()
    return casar_regua(pedido, classe_alvo, fichario), fichario


def casar_reguas_construcao_offline(
    pedido: PedidoVerificacao,
    classe_alvo: str,
) -> tuple[tuple[ReguaCasada, ...], LeitorFichario]:
    """Resolve réguas estáticas com fallback local, uma `ReguaCasada` por quesito."""
    fichario = _FicharioConstrucaoOffline()
    return casar_reguas(pedido, classe_alvo, fichario), fichario


def casar_regua(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    fichario: LeitorFichario,
    *,
    classes_alvos: Sequence[str] = (),
) -> ReguaCasada:
    """Resolve as réguas do pedido, valida compatibilidade estrutural e devolve `ReguaCasada`."""
    reguas = _carregar_reguas(
        pedido, classe_alvo, fichario, classes_alvos=classes_alvos
    )
    forma, plano = _validar_unidade_e_compatibilidade(
        pedido, classe_alvo, reguas, fichario, classes_alvos=classes_alvos
    )
    servico = _resolver_servico(reguas, forma, plano, classe_alvo=classe_alvo)
    return ReguaCasada(
        forma=forma,
        servico=servico,
        reguas=tuple(reguas),
        contra_o_que=plano,
    )


def casar_reguas(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    fichario: LeitorFichario,
    *,
    classes_alvos: Sequence[str] = (),
) -> tuple[ReguaCasada, ...]:
    """Resolve todas as réguas do pedido, valida compatibilidade e devolve uma `ReguaCasada` por quesito."""
    reguas = _carregar_reguas(
        pedido, classe_alvo, fichario, classes_alvos=classes_alvos
    )
    forma, plano = _validar_unidade_e_compatibilidade(
        pedido, classe_alvo, reguas, fichario, classes_alvos=classes_alvos
    )
    _validar_servicos_deterministicos(reguas, forma, plano, classe_alvo=classe_alvo)
    return tuple(
        ReguaCasada(
            forma=regua.forma,
            servico=_resolver_servico_regua(regua, regua.forma, plano, classe_alvo=classe_alvo),
            reguas=(regua,),
            contra_o_que=plano,
        )
        for regua in reguas
    )


def agrupar_reguas_codigo(
    reguas_casadas: Sequence[ReguaCasada],
) -> tuple[ReguaCasada, ...]:
    """Une réguas da família de código, interface e desenho num único lote do lint (#5282)."""
    if len(reguas_casadas) <= 1:
        return tuple(reguas_casadas)
    todas_familia = all(
        rc.forma in FORMAS_ITENS
        and rc.contra_o_que == "construcao"
        and rc.servico == SERVICO_LINT
        and bool(rc.reguas)
        and all(eh_chave_regua_codigo(r.chave) for r in rc.reguas)
        for rc in reguas_casadas
    )
    if not todas_familia:
        return tuple(reguas_casadas)
    fichas = tuple(r for rc in reguas_casadas for r in rc.reguas)
    return (
        ReguaCasada(
            forma=fichas[0].forma,
            servico=SERVICO_LINT,
            reguas=fichas,
            contra_o_que="construcao",
        ),
    )
