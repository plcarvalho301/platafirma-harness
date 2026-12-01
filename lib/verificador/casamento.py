"""casamento — seleção da régua e prova de compatibilidade estrutural `alvo × régua` (card #4454)."""
from __future__ import annotations

from cliente_io.recusa import Recusa

from .tipos import (
    MOTOR_SUITE_TESTES,
    REGUA_DECLARADO,
    REGUAS_SUITE_CANONICAS,
    SERVICO_EXECUTOR_TESTES,
    SERVICO_OPS,
    LeitorFichario,
    PedidoVerificacao,
    ReguaCasada,
    ReguaFicha,
)

_REGRA_CASAMENTO = "ato:verificar §Contra que régua e como ocorre o casamento?"
_REGRA_UNIDADE = "ato:verificar §Qual é a forma e a regra de unidade da chamada?"
_CHAVE_ONTOLOGIA = "gabarito:framework-da-ontologia"
_CHAVE_COBERTURA = "gabarito:cobertura"
_CLASSES_PROMOCAO_COBERTURA = frozenset({"stack", "servico"})
_CLASSES_PRODUCAO = frozenset({"servico", "stack", "release"})

REGUA_DECLARADO_CANONICA = ReguaFicha(
    chave=REGUA_DECLARADO,
    forma="gabarito",
    sobre=("shape:servico", "shape:stack"),
    contra_o_que="producao",
    garantido_por=SERVICO_OPS,
    versao="1",
)


def _carregar_reguas(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    fichario: LeitorFichario,
) -> list[ReguaFicha]:
    chaves = list(pedido.reguas)
    if not chaves:
        padrao = fichario.regua_padrao(classe_alvo)
        if not padrao:
            raise Recusa(
                1,
                "regua-inexistente",
                onde="regua",
                recebido=classe_alvo,
                regra=_REGRA_CASAMENTO,
                cura=f"a classe '{classe_alvo}' não declara régua padrão; informe --regua <chave>",
                proximo=f"{pedido.verbo} verificar {pedido.alvos[0]} --regua gabarito:<slug>",
            )
        chaves = [padrao]

    reguas: list[ReguaFicha] = []
    for chave in chaves:
        if chave in REGUAS_SUITE_CANONICAS:
            reguas.append(
                ReguaFicha(
                    chave=chave,
                    forma="suite",
                    sobre=("repositorio",),
                    contra_o_que="construcao",
                    garantido_por=MOTOR_SUITE_TESTES,
                    versao="1",
                )
            )
            continue
        ficha = fichario.ler_regua(chave)
        if ficha is None:
            raise Recusa(
                1,
                "regua-inexistente",
                onde="regua",
                recebido=chave,
                regra=_REGRA_CASAMENTO,
                cura=f"a régua '{chave}' não existe no fichário",
                proximo="busca consultar --classe gabarito",
            )
        reguas.append(ficha)
    return reguas


def _validar_unidade_e_compatibilidade(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    reguas: list[ReguaFicha],
    fichario: LeitorFichario,
) -> tuple[str, str]:
    formas = {r.forma for r in reguas}
    if len(formas) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=", ".join(r.chave for r in reguas),
            regra=_REGRA_UNIDADE,
            cura="não misture formas distintas (gabarito, teste, bateria) na mesma chamada",
            proximo=f"{pedido.verbo} verificar {pedido.alvos[0]} --regua {reguas[0].chave}",
        )
    forma = next(iter(formas))

    if forma in ("bateria", "suite") and len(reguas) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=", ".join(r.chave for r in reguas),
            regra=_REGRA_UNIDADE,
            cura=f"não é permitido repetir réguas de {forma} distintas na mesma chamada",
            proximo=f"{pedido.verbo} verificar {pedido.alvos[0]} --regua {reguas[0].chave}",
        )

    planos = {r.contra_o_que for r in reguas}
    if len(planos) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=", ".join(r.chave for r in reguas),
            regra=_REGRA_CASAMENTO,
            cura="todas as réguas da chamada devem operar sobre o mesmo plano (construcao ou producao)",
            proximo=f"{pedido.verbo} verificar {pedido.alvos[0]} --regua {reguas[0].chave}",
        )
    plano = next(iter(planos))

    for regua in reguas:
        if not _regua_compativel_com_alvo(classe_alvo, regua, fichario):
            raise Recusa(
                2,
                "regua-incompativel",
                onde="regua",
                recebido=f"{classe_alvo} × {regua.chave}",
                regra=_REGRA_CASAMENTO,
                cura=f"a régua '{regua.chave}' se aplica a {', '.join(regua.sobre)}, não a '{classe_alvo}'",
                proximo=f"busca ler {regua.chave}",
            )

    return forma, plano


_CLASSES_EM_REPOSITORIO = frozenset({"repositorio", "componente", "servico", "stack", "tela"})
_CLASSES_GABARITO_EM_REPOSITORIO = frozenset({"repositorio", "componente", "card", "figura"})


def _regua_compativel_com_alvo(
    classe_alvo: str,
    regua: ReguaFicha,
    fichario: LeitorFichario,
) -> bool:
    if not regua.sobre:
        return True
    if fichario.linhagem_compativel(classe_alvo, regua.sobre):
        return True
    classes_sobre = tuple(
        s.split(":", 1)[1] if s.startswith("classe:") else (s.split(":", 1)[0] if ":" in s else s)
        for s in regua.sobre
    )
    if fichario.linhagem_compativel(classe_alvo, classes_sobre):
        return True
    if regua.contra_o_que == "producao":
        return (
            classe_alvo == "release"
            and regua.chave == REGUA_DECLARADO
            and any(c in _CLASSES_PRODUCAO for c in classes_sobre)
        )
    if regua.contra_o_que != "construcao":
        return False
    if classe_alvo == "repositorio":
        permitidas = _CLASSES_EM_REPOSITORIO if regua.forma == "teste" else _CLASSES_GABARITO_EM_REPOSITORIO
        return any(c in permitidas for c in classes_sobre)
    return (
        classe_alvo == "release"
        and regua.chave == _CHAVE_COBERTURA
        and any(c in _CLASSES_PROMOCAO_COBERTURA for c in classes_sobre)
    )


def _resolver_servico(
    reguas: list[ReguaFicha],
    forma: str,
    plano: str,
    *,
    classe_alvo: str = "",
) -> str:
    if plano == "producao":
        servicos_prod = {r.garantido_por or SERVICO_OPS for r in reguas}
        if len(servicos_prod) > 1:
            raise Recusa(
                2,
                "regua-incompativel",
                onde="regua",
                recebido=", ".join(sorted(servicos_prod)),
                regra=_REGRA_UNIDADE,
                cura="não é permitido combinar réguas de serviços distintos na mesma chamada",
                proximo=f"busca ler {reguas[0].chave}",
            )
        return next(iter(servicos_prod))
    if forma == "suite":
        return MOTOR_SUITE_TESTES
    if forma == "bateria":
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="regua",
            recebido=reguas[0].chave,
            regra=_REGRA_CASAMENTO,
            cura="o executor de bateria ainda não está ligado nesta story",
        )
    if any(r.chave == _CHAVE_ONTOLOGIA for r in reguas):
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="regua",
            recebido=_CHAVE_ONTOLOGIA,
            regra=_REGRA_CASAMENTO,
            cura="o executor do framework da ontologia entra na story #4398",
        )
    if classe_alvo == "release" and len(reguas) == 1 and reguas[0].chave == _CHAVE_COBERTURA:
        return MOTOR_SUITE_TESTES

    if forma == "teste":
        servicos = {r.garantido_por or SERVICO_EXECUTOR_TESTES for r in reguas}
    else:
        sem_servico = [r for r in reguas if not r.garantido_por]
        if sem_servico:
            chaves = ", ".join(r.chave for r in sem_servico)
            raise Recusa(
                5,
                "sem-motor-deterministico",
                onde="regua",
                recebido=chaves,
                regra=_REGRA_CASAMENTO,
                cura="gabarito sem garantido-por exige julgamento probabilístico pela persona ou juiz por modelo",
                proximo=f"busca ler {sem_servico[0].chave}",
            )
        servicos = {r.garantido_por for r in reguas if r.garantido_por}

    if len(servicos) > 1:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=", ".join(sorted(servicos)),
            regra=_REGRA_UNIDADE,
            cura="não é permitido combinar réguas de serviços distintos na mesma chamada",
            proximo=f"busca ler {reguas[0].chave}",
        )

    return next(iter(servicos))


def casar_regua_producao_offline(
    pedido: PedidoVerificacao,
    classe_alvo: str,
) -> ReguaCasada:
    """Resolve `gabarito:declarado` por definição canônica local quando `casa-db` está fora."""
    chaves = pedido.reguas or (REGUA_DECLARADO,)
    if any(ch != REGUA_DECLARADO for ch in chaves):
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=", ".join(chaves),
            regra=_REGRA_CASAMENTO,
            cura="com o banco fora, apenas a régua gabarito:declarado possui fallback local de produção",
            proximo=f"{pedido.verbo} verificar instancia {pedido.alvos[0]} --regua declarado",
        )
    if classe_alvo not in _CLASSES_PRODUCAO:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="regua",
            recebido=f"{classe_alvo} × {REGUA_DECLARADO}",
            regra=_REGRA_CASAMENTO,
            cura=f"a régua '{REGUA_DECLARADO}' se aplica a servico, stack e release, não a '{classe_alvo}'",
            proximo=f"busca ler {REGUA_DECLARADO}",
        )
    return ReguaCasada(
        forma="gabarito",
        servico=SERVICO_OPS,
        reguas=(REGUA_DECLARADO_CANONICA,),
        contra_o_que="producao",
    )


def casar_regua(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    fichario: LeitorFichario,
) -> ReguaCasada:
    """Resolve as réguas do pedido, valida compatibilidade estrutural e devolve `ReguaCasada`."""
    reguas = _carregar_reguas(pedido, classe_alvo, fichario)
    forma, plano = _validar_unidade_e_compatibilidade(pedido, classe_alvo, reguas, fichario)
    servico = _resolver_servico(reguas, forma, plano, classe_alvo=classe_alvo)
    return ReguaCasada(
        forma=forma,
        servico=servico,
        reguas=tuple(reguas),
        contra_o_que=plano,
    )
