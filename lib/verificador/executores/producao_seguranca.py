"""Verificadores de perímetro de segurança no plano `producao` (story #4759).

Implementa as oito classes de `seg verificar` sobre as checagens vigentes da casa,
sem criar controle novo e sem importar `bin/_release/conferir/`:
- `alcance`: cadeia de 5 saltos em `bin/_lint/alcance.py::cadeia_de_alcance`;
- `pdp`: sonda independente dos PEPs via `sondas_host.sondar_pdp_servidores`;
- `sessao-orfa`: sonda via `psycopg` somente-leitura em loopback (sem `docker exec`);
- `politica`: validação de `core/acesso/politica.yaml` via `pdp.Politica.de_arquivo`;
- `identidade`: varredura de órfãos de `bin/_acesso/desligar.py orfaos` (saída 5 se realm/registro fora);
- `casco`: avaliação OpenSCAP sobre o datastream derivado para o perfil pedido;
- `isolacao`: medição de isolação de contas via `lib/isolacao/medir_isolacao.py`;
- `segredo`: comparação apenas de nomes exigidos em `stacks.json` × existência no cofre,
  jamais abrindo ou lendo conteúdo de arquivos de segredo.
"""
from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from cliente_io.recusa import Recusa

from ..emissao import resolver_versao_servico_real
from ..sondas_host import (
    TABELAS_SESSAO_ORFA,
    servidores_pdp_padrao,
    sondar_pdp_servidores,
    sondar_sessao_orfa,
)
from ..tipos import (
    AlvoColhido,
    AmbienteVerificacao,
    Apontamento,
    NaoJulgado,
    PedidoVerificacao,
    QuesitoResolvido,
    ReguaCasada,
    ReguaFicha,
    ResultadoJulgamento,
    VereditoItem,
)
from .producao_operacao import item_veredito, parcial_nao_olhado

_REGRA_SEG = "ato:verificar §Como o veredito se forma?"
_SAIDA_INCOMPLETA = 5
_VERSAO_FORMATO_STACKS = 1
_TIMEOUT_IDENTIDADE_S = 90.0
_TIMEOUT_OSCAP_S = 240.0
_CONSTATACAO: Mapping[str, str] = {
    "sim": "conforme",
    "nao": "divergente",
    "nao-sei": "inconclusivo",
}


def _harness_raiz() -> Path:
    env_h = (os.environ.get("PF_HARNESS_DIR") or "").strip()
    if env_h and Path(env_h).is_dir():
        return Path(env_h).resolve()
    return Path(__file__).resolve().parents[3]


def _instancia_dir() -> Path:
    return Path(
        (os.environ.get("PF_INSTANCIA_DIR") or os.environ.get("PLATAFIRMA_INSTANCIA") or "/srv/platafirma/casa").strip()
    )


def _politica_dir() -> Path:
    env_dir = (
        os.environ.get("ACESSO_POLITICA_DIR")
        or os.environ.get("ACESSO_PDP_DIR")
        or os.environ.get("PDP_DIR")
        or ""
    ).strip()
    if env_dir:
        return Path(env_dir)
    release = Path((os.environ.get("PLATAFIRMA_RELEASE") or "/opt/platafirma/current").strip())
    return release / "core" / "acesso"


def _construir_item(
    alvo: str,
    resultado: str,
    motor: str,
    apontamentos: Sequence[Apontamento] = (),
    *,
    servido: Mapping[str, Any] | None = None,
) -> VereditoItem:
    return VereditoItem(
        alvo=alvo,
        resultado=resultado,
        constatacao=_CONSTATACAO.get(resultado, "inconclusivo"),
        apontamentos=tuple(apontamentos),
        motor=motor,
        versao_servico=resolver_versao_servico_real(),
        servido=servido,
    )


def _carregar_modulo_alcance(harness: Path) -> Any:
    bin_dir = str(harness / "bin")
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    return importlib.import_module("_lint.alcance")


def _apontamentos_alcance(alvo: str, res: Mapping[str, Any]) -> list[Apontamento]:
    aponts: list[Apontamento] = []
    for salto, valor, detalhe, fonte_verdade in res.get("saltos") or ():
        if valor in ("QUEBRA", "NEGA", "BLOQUEIA", "indeterminavel"):
            aponts.append(
                Apontamento(
                    item="ALC1",
                    alvo=alvo,
                    lugar=f"{salto} ({fonte_verdade})",
                    exigencia=f"{valor}: {detalhe}",
                    severidade="bloqueante" if valor != "indeterminavel" else "aviso",
                    cura="alinhe sujeitos.yaml, politica.yaml e superficies.yaml para o par sujeito/fonte",
                )
            )
    nota = res.get("nota")
    if nota:
        sev = "bloqueante" if str(nota).startswith("[RISCO]") else "aviso"
        aponts.append(
            Apontamento(
                item="ALC2",
                alvo=alvo,
                lugar="ACL do alvo (core/acesso/superficies.yaml::portao)",
                exigencia=str(nota),
                severidade=sev,
                cura="confira a imposição do PDP no portão do alvo",
            )
        )
    if not aponts and res.get("estado") != "conforme" and res.get("motivo"):
        aponts.append(
            Apontamento(
                item="ALC0",
                alvo=alvo,
                lugar="alcance",
                exigencia=str(res["motivo"]),
                severidade="bloqueante" if res.get("estado") == "divergente" else "aviso",
                cura="verifique o par <sujeito>:<fonte> e o catálogo de superfícies",
            )
        )
    return aponts


def _verificar_alcance(
    pedido: PedidoVerificacao,
    regua: ReguaCasada,
    _ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    harness = _harness_raiz()
    mod = _carregar_modulo_alcance(harness)
    pol_dir = str(_politica_dir())
    mapa_res = {"conforme": "sim", "divergente": "nao", "indeterminavel": "nao-sei"}
    itens: list[VereditoItem] = []

    for chave in pedido.alvos:
        resto = chave.removeprefix("alcance:")
        sujeito, sep, fonte = resto.partition(":")
        if not sep or not sujeito or not fonte:
            raise Recusa(
                2,
                "chave-invalida",
                onde="alvo",
                recebido=chave,
                regra=_REGRA_SEG,
                cura="o alvo de alcance deve seguir a forma alcance:<sujeito>:<fonte>",
                proximo="seg verificar alcance:<sujeito>:<fonte>",
            )
        res = mod.cadeia_de_alcance(sujeito, fonte, str(harness), pol_dir)
        resultado = mapa_res.get(str(res.get("estado") or ""), "nao-sei")
        servido = {
            "sujeito": sujeito,
            "fonte": fonte,
            "fechou": bool(res.get("fechou")),
            "elo": list(res["elo"]) if res.get("elo") else None,
            "saltos": [
                {"salto": s, "valor": v, "detalhe": d, "origem": o}
                for s, v, d, o in (res.get("saltos") or ())
            ],
        }
        itens.append(
            _construir_item(
                chave,
                resultado,
                regua.servico,
                _apontamentos_alcance(chave, res),
                servido=servido,
            )
        )
    return itens


def _resolver_servidores_pdp(pedido: PedidoVerificacao) -> list[str] | None:
    inst = str(_instancia_dir())
    validos = {s["nome"] for s in servidores_pdp_padrao(inst)}
    selecionados: list[str] = []
    for chave in pedido.alvos:
        slug = chave.removeprefix("pdp:").strip()
        if slug in ("", "*"):
            return None
        if slug not in validos:
            raise Recusa(
                1,
                "alvo-inexistente",
                onde="alvo",
                recebido=chave,
                regra=_REGRA_SEG,
                cura=f"servidor PDP desconhecido: '{slug}' (válidos: {', '.join(sorted(validos))})",
                proximo="seg verificar pdp",
            )
        selecionados.append(slug)
    return selecionados


def _verificar_pdp(
    pedido: PedidoVerificacao,
    regua: ReguaCasada,
    ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    alvos_srv = _resolver_servidores_pdp(pedido)
    sonda = sondar_pdp_servidores(alvos_srv, prazo_s=ambiente.prazo_s)
    esperado = sonda.get("resumo_esperado") or ""
    tag = sonda.get("tag_current") or "(sem tag)"

    itens: list[VereditoItem] = []
    nao_olhados: list[str] = []
    for entry in sonda.get("servidores") or ():
        chave = f"pdp:{entry['nome']}"
        if entry.get("nao_olhado") or not esperado:
            motivo = str(entry.get("erro") or sonda.get("erro_current") or "resumo indisponivel")
            nao_olhados.append(f"{entry['nome']}: {motivo}")
            ap = ("PDP0", entry["nome"], f"não consegui ler o resumo do PDP: {motivo}", "verifique /health e a release current")
            itens.append(item_veredito(chave, "nao-sei", regua.servico, apontamento=ap))
            continue
        resumo = str(entry.get("resumo") or "")
        fonte = str(entry.get("fonte") or "")
        servido = {"tag": tag, "resumo": resumo[:12], "esperado": esperado[:12], "fonte": fonte}
        if resumo != esperado:
            ap = (
                "PDP1",
                entry["nome"],
                f"resumo carregado ({resumo[:12]} via {fonte}) difere da release current ({esperado[:12]})",
                f"reinicie {entry['nome']} sobre a release current e repita seg verificar pdp",
            )
            itens.append(item_veredito(chave, "nao", regua.servico, apontamento=ap, servido=servido))
        else:
            itens.append(item_veredito(chave, "sim", regua.servico, servido=servido))

    if nao_olhados:
        raise parcial_nao_olhado(
            "pdp",
            ",".join(pedido.alvos),
            f"sonda de PDP incompleta: {'; '.join(nao_olhados)}",
            itens,
            proximo="seg verificar pdp",
        )
    return itens


def _selecionar_tabelas_sessao_orfa(pedido: PedidoVerificacao) -> list[tuple[str, str, str]]:
    selecionadas: list[tuple[str, str, str]] = []
    vistas: set[str] = set()
    for chave in pedido.alvos:
        slug = chave.removeprefix("sessao-orfa:").strip()
        if slug in ("", "*"):
            return list(TABELAS_SESSAO_ORFA)
        filtro = slug.lower()
        casadas = [t for t in TABELAS_SESSAO_ORFA if filtro in t[0].lower()]
        if not casadas:
            raise Recusa(
                1,
                "alvo-inexistente",
                onde="alvo",
                recebido=chave,
                regra=_REGRA_SEG,
                cura=f"nenhuma tabela monitorada de sessão órfã corresponde a '{slug}'",
                proximo="seg verificar sessao-orfa",
            )
        for tab in casadas:
            if tab[0] not in vistas:
                vistas.add(tab[0])
                selecionadas.append(tab)
    return selecionadas


def _verificar_sessao_orfa(
    pedido: PedidoVerificacao,
    regua: ReguaCasada,
    ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    tabelas = _selecionar_tabelas_sessao_orfa(pedido)
    sonda = sondar_sessao_orfa(tabelas, prazo_s=float(ambiente.prazo_s))
    itens: list[VereditoItem] = []

    for med in sonda.get("itens") or ():
        chave = f"sessao-orfa:{med['tabela']}"
        orfaos = int(med["total_orfaos"])
        base = int(med["base"])
        total = int(med["total_com_sessao"])
        servido = {"orfaos": orfaos, "base": base, "total_com_sessao": total}
        if orfaos > base:
            novos = orfaos - base
            ap = (
                "SO1",
                med["tabela"],
                f"{orfaos} órfãos ({novos} novo(s) acima da linha de base de {base}; {total} total com chave)",
                "investigue a origem da gravação com sessao_id inexistente em sessao.sessao",
            )
            itens.append(item_veredito(chave, "nao", regua.servico, apontamento=ap, servido=servido))
        else:
            itens.append(item_veredito(chave, "sim", regua.servico, servido=servido))

    erros = list(sonda.get("erros") or ())
    for nome_tab, motivo in erros:
        chave = f"sessao-orfa:{nome_tab}"
        ap = ("SO0", nome_tab, f"não foi possível consultar {nome_tab}: {motivo}", "confira conexão loopback e permissão de leitura")
        itens.append(item_veredito(chave, "nao-sei", regua.servico, apontamento=ap))

    if erros:
        resumo_erros = "; ".join(f"{t}: {m}" for t, m in erros)
        raise parcial_nao_olhado(
            "sessao-orfa",
            ",".join(pedido.alvos),
            f"consulta de sessão órfã incompleta: {resumo_erros}",
            itens,
            proximo="seg verificar sessao-orfa",
        )
    return itens


def _verificar_politica(
    pedido: PedidoVerificacao,
    regua: ReguaCasada,
    _ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    pol_dir = _politica_dir()
    pol_path = pol_dir / "politica.yaml"
    if not pol_path.is_file():
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="politica",
            recebido=str(pol_path),
            regra=_REGRA_SEG,
            cura=f"PAP ausente em {pol_path}",
            proximo="ops listar arvore-da-release release",
        )
    pol_str = str(pol_dir)
    if pol_str not in sys.path:
        sys.path.insert(0, pol_str)
    alvo = pedido.alvos[0]
    try:
        mod_pdp = importlib.import_module("pdp")
        pol = mod_pdp.Politica.de_arquivo(pol_path)
    except (ImportError, OSError) as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="politica",
            recebido=str(pol_path),
            regra=_REGRA_SEG,
            cura=f"módulo pdp ou arquivo de política ilegível em {pol_dir}: {exc}",
            proximo="ops listar arvore-da-release release",
        ) from exc
    except Exception as exc:  # noqa: BLE001 — erro de validação do PAP vira divergente
        ap = (
            "POL1",
            str(pol_path),
            f"política de acesso inválida: {exc}",
            "corrija core/acesso/politica.yaml na bancada e promova a release",
        )
        return [item_veredito(alvo, "nao", regua.servico, apontamento=ap)]
    servido = {
        "dominios": len(pol.dominios),
        "papeis": len(pol.papeis),
        "regras": len(pol.regras),
        "raizes_org": list(pol.raizes_org),
    }
    return [item_veredito(alvo, "sim", regua.servico, servido=servido)]


def _parsear_achados_identidade(alvo: str, saida: str) -> tuple[list[Apontamento], list[str]]:
    aponts: list[Apontamento] = []
    nao_medidos: list[str] = []
    for linha in saida.splitlines():
        limpa = linha.strip()
        if not limpa or limpa.startswith(("nota:", "nenhum residuo:", "REPROVADO:")):
            continue
        if "NAO MEDIDO" in limpa:
            nao_medidos.append(limpa)
            continue
        if "achado(s) —" in limpa:
            continue
        aponts.append(
            Apontamento(
                item="ID1",
                alvo=alvo,
                lugar="identidade",
                exigencia=limpa,
                severidade="bloqueante",
                cura="trate o achado por seg conceder, seg revogar, seg importar ou seg desligar",
            )
        )
    return aponts, nao_medidos


def _verificar_identidade(
    pedido: PedidoVerificacao,
    regua: ReguaCasada,
    ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    harness = _harness_raiz()
    script = harness / "bin" / "_acesso" / "desligar.py"
    alvo = pedido.alvos[0]
    if not script.is_file():
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="identidade",
            recebido=str(script),
            regra=_REGRA_SEG,
            cura=f"módulo de varredura de identidades ausente em {script}",
        )
    timeout_s = max(0.5, min(float(ambiente.prazo_s), _TIMEOUT_IDENTIDADE_S))
    try:
        proc = subprocess.run(
            [sys.executable, str(script), "orfaos"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        item = item_veredito(
            alvo,
            "nao-sei",
            regua.servico,
            apontamento=("ID0", "provedor-de-identidade", f"checagem de identidade não olhada: {exc}", "verifique Keycloak e o banco de identidade"),
        )
        raise parcial_nao_olhado("identidade", alvo, f"provedor de identidade não respondeu ({exc}); checagem não olhada", [item], proximo="seg verificar identidade") from exc

    saida = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    aponts, nao_medidos = _parsear_achados_identidade(alvo, saida)
    if proc.returncode == _SAIDA_INCOMPLETA or nao_medidos or proc.returncode not in (0, 1):
        detalhe = "; ".join(nao_medidos) if nao_medidos else (proc.stderr.strip() or f"desligar.py saiu {proc.returncode}")
        ap_incomp = Apontamento(
            item="ID0",
            alvo=alvo,
            lugar="provedor-de-identidade",
            exigencia=f"checagem incompleta (não olhou): {detalhe}",
            severidade="bloqueante",
            cura="restabeleça o provedor de identidade (Keycloak) e o registro de concessões e repita seg verificar identidade",
        )
        item = _construir_item(alvo, "nao-sei", regua.servico, [*aponts, ap_incomp])
        raise parcial_nao_olhado(
            "identidade",
            alvo,
            f"provedor de identidade ou registro não olhado: {detalhe}",
            [item],
            proximo="seg verificar identidade",
        )

    if proc.returncode == 1 or aponts:
        return [_construir_item(alvo, "nao", regua.servico, aponts)]
    return [item_veredito(alvo, "sim", regua.servico, servido={"achados": 0})]


def _parsear_saida_oscap(texto: str) -> tuple[dict[str, int], list[tuple[str, str]]]:
    contagem: dict[str, int] = {}
    falhas: list[tuple[str, str]] = []
    titulo = ""
    regra = ""
    for linha_bruta in texto.replace("\r", "").splitlines():
        if linha_bruta.startswith("Title\t"):
            titulo = linha_bruta.split("\t", 1)[1].strip()
        elif linha_bruta.startswith("Rule\t"):
            regra = linha_bruta.split("\t", 1)[1].strip()
        elif linha_bruta.startswith("Result\t"):
            estado = linha_bruta.split("\t", 1)[1].strip()
            contagem[estado] = contagem.get(estado, 0) + 1
            if estado == "fail":
                falhas.append((titulo or regra or "regra", regra))
    return contagem, falhas


def _verificar_casco(
    pedido: PedidoVerificacao,
    regua: ReguaCasada,
    ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    oscap_bin = shutil.which("oscap")
    if not oscap_bin:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="casco",
            recebido="oscap",
            regra=_REGRA_SEG,
            cura="binário oscap ausente no host",
        )
    out_dir = Path((os.environ.get("SEG_OSCAP_DIR") or str(_instancia_dir() / "var" / "oscap")).strip())
    datastream = out_dir / "regua" / "ssg-ubuntu2404-ds-sem-cpe.xml"
    if not datastream.is_file():
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="casco",
            recebido=str(datastream),
            regra=_REGRA_SEG,
            cura=f"datastream derivado ausente em {datastream}; rode seg ssg derivar ssg-ubuntu2404-ds.xml",
            proximo="seg ssg derivar ssg-ubuntu2404-ds.xml",
        )

    itens: list[VereditoItem] = []
    incompletos: list[str] = []
    eh_root = os.geteuid() == 0
    limite_mono = time.monotonic() + max(0.5, float(ambiente.prazo_s))

    for chave in pedido.alvos:
        perfil = chave.removeprefix("casco:").strip()
        if not perfil or perfil == "*":
            raise Recusa(
                2,
                "chave-invalida",
                onde="alvo",
                recebido=chave,
                regra=_REGRA_SEG,
                cura="seg verificar casco exige perfil explícito (casco:<perfil>)",
                proximo="seg verificar casco:<perfil>",
            )
        restante = limite_mono - time.monotonic()
        if restante <= 0.0:
            incompletos.append(f"{perfil}: prazo esgotado")
            itens.append(
                item_veredito(chave, "nao-sei", regua.servico, apontamento=("CASCO0", perfil, "prazo monotônico esgotado antes de rodar oscap", "repita a avaliação"))
            )
            continue
        timeout_s = max(0.5, min(restante, _TIMEOUT_OSCAP_S))
        try:
            proc = subprocess.run(
                [oscap_bin, "xccdf", "eval", "--profile", f"xccdf_org.ssgproject.content_profile_{perfil}", str(datastream)],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            incompletos.append(f"{perfil}: {exc}")
            itens.append(
                item_veredito(chave, "nao-sei", regua.servico, apontamento=("CASCO0", perfil, f"oscap não concluiu: {exc}", "repita a avaliação"))
            )
            continue

        contagem, falhas = _parsear_saida_oscap(proc.stdout or "")
        aponts = [
            Apontamento(
                item="CASCO1",
                alvo=chave,
                lugar=regra_id or perfil,
                exigencia=f"regra OpenSCAP falhou: {titulo}",
                severidade="bloqueante",
                cura=f"endureça o host para a regra {regra_id or titulo} ou revise o perfil {perfil}",
            )
            for titulo, regra_id in falhas
        ]
        servido = {"perfil": perfil, "root": eh_root, "contagem": contagem}
        nao_avaliadas = contagem.get("error", 0) + contagem.get("unknown", 0) + contagem.get("notchecked", 0)
        if not eh_root or nao_avaliadas > 0 or not contagem:
            motivo = (
                "executado sem root — regras de /etc/shadow, /boot e sysctl não foram avaliadas"
                if not eh_root
                else (f"{nao_avaliadas} regra(s) não avaliada(s)" if nao_avaliadas > 0 else "nenhuma regra avaliada pelo perfil")
            )
            incompletos.append(f"{perfil}: {motivo}")
            aponts.append(
                Apontamento(
                    item="CASCO0",
                    alvo=chave,
                    lugar=perfil,
                    exigencia=f"avaliação incompleta: {motivo}",
                    severidade="bloqueante",
                    cura="execute como root com o perfil válido para fechar conformidade do casco",
                )
            )
            itens.append(_construir_item(chave, "nao" if falhas else "nao-sei", regua.servico, aponts, servido=servido))
        elif falhas:
            itens.append(_construir_item(chave, "nao", regua.servico, aponts, servido=servido))
        else:
            itens.append(_construir_item(chave, "sim", regua.servico, servido=servido))

    if incompletos:
        raise parcial_nao_olhado(
            "casco",
            ",".join(pedido.alvos),
            f"avaliação do casco incompleta: {'; '.join(incompletos)}",
            itens,
            proximo=f"seg verificar {pedido.alvos[0]}",
        )
    return itens


def _avaliar_conta_isolacao(
    conta: str,
    checagens: Sequence[tuple[str, str, str]],
    motor: str,
    mod_iso: Any,
) -> tuple[VereditoItem, bool]:
    chave = f"isolacao:{conta}"
    aponts: list[Apontamento] = []
    n_ok = 0
    n_falha = 0
    n_nao_med = 0
    for estado, verif, detalhe in checagens:
        if estado == mod_iso.OK:
            n_ok += 1
        elif estado == mod_iso.FALHA:
            n_falha += 1
            aponts.append(
                Apontamento(
                    item="ISO1",
                    alvo=chave,
                    lugar=verif,
                    exigencia=detalhe,
                    severidade="bloqueante",
                    cura=f"restaure o isolamento da conta '{conta}' para a checagem '{verif}'",
                )
            )
        elif estado == mod_iso.NAO_MEDIDO:
            n_nao_med += 1
            aponts.append(
                Apontamento(
                    item="ISO0",
                    alvo=chave,
                    lugar=verif,
                    exigencia=f"não medido: {detalhe}",
                    severidade="bloqueante",
                    cura=f"restabeleça a travessia de medição para a conta '{conta}'",
                )
            )
    servido = {"conta": conta, "ok": n_ok, "falha": n_falha, "nao_medido": n_nao_med}
    if n_falha > 0:
        return _construir_item(chave, "nao", motor, aponts, servido=servido), (n_nao_med > 0)
    if n_nao_med > 0:
        return _construir_item(chave, "nao-sei", motor, aponts, servido=servido), True
    return _construir_item(chave, "sim", motor, servido=servido), False


def _verificar_isolacao(
    pedido: PedidoVerificacao,
    regua: ReguaCasada,
    _ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    from isolacao import medir_isolacao

    contas: list[str] = []
    for chave in pedido.alvos:
        slug = chave.removeprefix("isolacao:").strip()
        if slug in ("", "*"):
            contas.extend(
                tuple(os.environ.get("SEG_CONTAS_ISOLADAS", "").split())
                or medir_isolacao.CONTAS_PADRAO
            )
        else:
            contas.append(slug)

    contas_unicas = tuple(dict.fromkeys(c for c in contas if c))
    if not contas_unicas:
        item = item_veredito(
            pedido.alvos[0],
            "nao-sei",
            regua.servico,
            apontamento=(
                "ISO0",
                pedido.alvos[0],
                "nenhuma conta segregada informada e SEG_CONTAS_ISOLADAS vazia — isolação não medida",
                "informe isolacao:<conta> ou defina SEG_CONTAS_ISOLADAS antes de verificar",
            ),
            servido={"contas": [], "nota": "nenhuma conta segregada ativa configurada"},
        )
        raise parcial_nao_olhado(
            "isolacao",
            ",".join(pedido.alvos),
            "nenhuma conta segregada informada e SEG_CONTAS_ISOLADAS vazia (medição não realizada)",
            [item],
            proximo="seg verificar isolacao:<conta>",
        )

    res = medir_isolacao.medir(contas_unicas)
    por_conta: dict[str, list[tuple[str, str, str]]] = {c: [] for c in contas_unicas}
    for estado, conta, verif, detalhe in res:
        por_conta.setdefault(conta, []).append((estado, verif, detalhe))

    itens: list[VereditoItem] = []
    incompletas: list[str] = []
    for conta, checagens in por_conta.items():
        item, incompleta = _avaliar_conta_isolacao(conta, checagens, regua.servico, medir_isolacao)
        itens.append(item)
        if incompleta:
            incompletas.append(conta)

    if incompletas:
        raise parcial_nao_olhado(
            "isolacao",
            ",".join(pedido.alvos),
            f"medição de isolação incompleta para conta(s): {', '.join(incompletas)}",
            itens,
            proximo="seg verificar isolacao",
        )
    return itens


def _resolver_caminho_segredo_exigido(declarado: str, base_stack: Path) -> Path | None:
    """Resolve caminho de segredo exigido dentro das raízes autorizadas, sem ler conteúdo."""
    if not declarado or declarado.startswith("~") or ".." in declarado:
        return None
    inst = str(_instancia_dir()).rstrip("/") + "/"
    rel_raiz = (os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma").rstrip("/") + "/"
    rel_cur = (os.environ.get("PLATAFIRMA_RELEASE") or "/opt/platafirma/current").rstrip("/") + "/"
    if declarado.startswith((inst, rel_raiz, rel_cur)):
        return Path(declarado)
    if declarado.startswith("/"):
        return None
    return base_stack / declarado


def _carregar_projecao_stacks() -> list[Mapping[str, Any]]:
    proj_dir = Path(
        (
            os.environ.get("PF_PROJECOES_DIR")
            or os.path.join(os.environ.get("PF_RELEASE_RAIZ") or "/opt/platafirma", "projecoes")
        ).strip()
    )
    proj_arq = proj_dir / "current" / "stacks.json"
    if not proj_arq.is_file():
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="segredo",
            recebido=str(proj_arq),
            regra=_REGRA_SEG,
            cura=f"projeção de stacks ausente em {proj_arq}",
            proximo="ops listar arvore-da-release release",
        )
    try:
        bruto = json.loads(proj_arq.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="segredo",
            recebido=str(proj_arq),
            regra=_REGRA_SEG,
            cura=f"projeção de stacks ilegível em {proj_arq}: {exc}",
        ) from exc
    if isinstance(bruto, Mapping):
        proc = bruto.get("procedencia")
        if isinstance(proc, Mapping) and proc.get("versao_formato") != _VERSAO_FORMATO_STACKS:
            raise Recusa(
                3,
                "dependencia-sem-resposta",
                onde="segredo",
                recebido=str(proc.get("versao_formato")),
                regra=_REGRA_SEG,
                cura="versao_formato desconhecida na projeção de stacks",
            )
        stacks = bruto.get("stacks")
    else:
        stacks = bruto
    if not isinstance(stacks, list):
        raise Recusa(
            3,
            "dependencia-sem-resposta",
            onde="segredo",
            recebido=str(proj_arq),
            regra=_REGRA_SEG,
            cura="projeção de stacks sem lista de stacks",
        )
    return [s for s in stacks if isinstance(s, Mapping) and s.get("slug")]


def _checar_presenca_segredo(caminho: Path | None) -> str:
    """Confere presença ou isolamento de segredo por metadado, sem abrir nem ler o arquivo."""
    if caminho is None:
        return "ausente"
    try:
        if caminho.exists():
            return "presente"
    except PermissionError:
        return "isolado"
    try:
        if caminho.parent.is_dir() and not os.access(caminho.parent, os.X_OK):
            return "isolado"
    except PermissionError:
        return "isolado"
    return "ausente"


def _avaliar_segredos_stack(
    slug: str,
    exigidos: Sequence[Any],
    base_stack: Path,
    motor: str,
) -> tuple[VereditoItem, bool]:
    chave = f"segredo:{slug}"
    aponts: list[Apontamento] = []
    presentes = 0
    ausentes = 0
    isolados = 0

    for nome_raw in exigidos:
        nome = str(nome_raw or "").strip()
        if not nome:
            continue
        caminho = _resolver_caminho_segredo_exigido(nome, base_stack)
        estado_seg = _checar_presenca_segredo(caminho)
        if estado_seg == "presente":
            presentes += 1
            continue
        if estado_seg == "isolado":
            isolados += 1
            aponts.append(
                Apontamento(
                    item="SEG0",
                    alvo=chave,
                    lugar=f"{slug}/{nome}",
                    exigencia=(
                        f"presença do segredo não comprovada "
                        f"(permissão negada ao inspecionar): {slug}/{nome}"
                    ),
                    severidade="bloqueante",
                    cura=f"execute a conferência com permissão de travessia para comprovar {slug}/{nome}",
                )
            )
            continue
        ausentes += 1
        aponts.append(
            Apontamento(
                item="SEG1",
                alvo=chave,
                lugar=f"{slug}/{nome}",
                exigencia=f"segredo exigido ausente no cofre: {slug}/{nome}",
                severidade="bloqueante",
                cura=f"grave ou gere o segredo com seg segredo gerar {slug}/{nome}",
            )
        )

    servido = {"exigidos": len(exigidos), "presentes": presentes, "isolados": isolados}
    if ausentes > 0:
        resultado = "nao"
    elif isolados > 0:
        resultado = "nao-sei"
    else:
        resultado = "sim"
    return _construir_item(chave, resultado, motor, aponts, servido=servido), (isolados > 0)


def _verificar_segredo(
    pedido: PedidoVerificacao,
    regua: ReguaCasada,
    _ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Compara nomes exigidos em `stacks.json` contra existência no cofre, sem ler valores."""
    stacks = _carregar_projecao_stacks()
    por_slug = {str(s["slug"]): s for s in stacks}
    cofre = Path((os.environ.get("SEG_SECRETS_DIR") or str(_instancia_dir() / "segredos")).strip())

    slugs_alvo: list[str] = []
    for chave in pedido.alvos:
        slug = chave.removeprefix("segredo:").strip()
        if slug in ("", "*"):
            slugs_alvo = sorted(por_slug)
            break
        if slug not in por_slug:
            raise Recusa(
                1,
                "alvo-inexistente",
                onde="alvo",
                recebido=chave,
                regra=_REGRA_SEG,
                cura=f"stack '{slug}' não consta na projeção de stacks",
                proximo="seg verificar segredo",
            )
        if slug not in slugs_alvo:
            slugs_alvo.append(slug)

    itens: list[VereditoItem] = []
    nao_comprovados: list[str] = []
    for slug in slugs_alvo:
        bruto_seg = por_slug[slug].get("segredos") or []
        exigidos = list(bruto_seg) if isinstance(bruto_seg, list) else [bruto_seg]
        item, teve_isolado = _avaliar_segredos_stack(slug, exigidos, cofre / slug, regua.servico)
        itens.append(item)
        if teve_isolado:
            nao_comprovados.append(slug)
    if nao_comprovados:
        raise parcial_nao_olhado(
            "segredo",
            ",".join(pedido.alvos),
            f"presença de segredo não comprovada por falta de permissão em: {', '.join(nao_comprovados)}",
            itens,
            proximo=f"seg verificar {pedido.alvos[0]}",
        )
    return itens


_DESPACHANTES_SEG: Mapping[str, Any] = {
    "alcance": _verificar_alcance,
    "pdp": _verificar_pdp,
    "sessao-orfa": _verificar_sessao_orfa,
    "politica": _verificar_politica,
    "identidade": _verificar_identidade,
    "casco": _verificar_casco,
    "isolacao": _verificar_isolacao,
    "segredo": _verificar_segredo,
}


def executar_verificacao_seguranca(
    pedido: PedidoVerificacao,
    classe_alvo: str,
    regua_casada: ReguaCasada,
    ambiente: AmbienteVerificacao,
) -> list[VereditoItem]:
    """Despacha uma das oito classes de perímetro de `seg verificar`."""
    fn = _DESPACHANTES_SEG.get(classe_alvo)
    if fn is None:
        raise Recusa(
            2,
            "regua-incompativel",
            onde="alvo",
            recebido=classe_alvo,
            regra=_REGRA_SEG,
            cura=f"a verificação de segurança não suporta a classe '{classe_alvo}'",
        )
    return fn(pedido, regua_casada, ambiente)


class JulgadorProducaoSeguranca:
    """Adaptador `JulgadorProtocol` para verificações de perímetro de segurança."""

    def __init__(self, ambiente: AmbienteVerificacao) -> None:
        self._ambiente = ambiente

    def julgar(self, quesito: QuesitoResolvido, alvo: AlvoColhido) -> ResultadoJulgamento:
        regua = ReguaFicha(
            chave=quesito.chave,
            forma=quesito.forma,
            sobre=quesito.trata_de,
            contra_o_que=quesito.contra_o_que,
            garantido_por=quesito.apoia_se_em,
            versao=quesito.versao,
            itens=quesito.itens,
        )
        rc = ReguaCasada(
            forma=quesito.forma,
            servico=quesito.apoia_se_em,
            reguas=(regua,),
            contra_o_que=quesito.contra_o_que,
        )
        pedido = PedidoVerificacao(alvos=(alvo.chave_canonica,), reguas=(quesito.chave,))
        itens = executar_verificacao_seguranca(pedido, alvo.classe, rc, self._ambiente)
        aponts = tuple(ap for item in itens for ap in item.apontamentos)
        tem_nao_sei = any(item.resultado == "nao-sei" for item in itens)
        abst = ("inconclusivo",) if tem_nao_sei else ()
        return ResultadoJulgamento(
            servico=quesito.apoia_se_em,
            versao_servico=resolver_versao_servico_real(),
            apontamentos=aponts,
            nao_julgados=tuple(NaoJulgado(item=nj) for item in itens for nj in item.nao_julgados),
            abstencoes_bloqueantes=abst,
            modo="enquadrou",
            metodo="deterministico",
        )
