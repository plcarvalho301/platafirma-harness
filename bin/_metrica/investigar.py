"""metrica investigar — a linha inteira do registro da porta, só com um card de incidente.

    metrica investigar <AAAA-MM-DD> --incidente <card> [--hora HH:MM-HH:MM] [--sessao <prefixo-ou-id>] [--tool <verbo>]
                       [--classe <c>] [--limite N] [--resumo]

MODULO IMPORTAVEL (como `abertura` e `particao`): `_metrica.cli` o despacha antes do parser comum, porque os
argumentos são outros. Aqui não se abre o diretório do bruto: quem lê o arquivo é só `lib/oplog` (`ler_inteiras`,
que exige o número do incidente e grava o `leitura_bruto` antes de entregar).

A REGRA: o argumento, o texto de erro, a identidade e o texto do turno só saem por este ato, com o card do incidente que
pede a leitura. Vale o incidente em qualquer estado, porque a causa também se procura depois de o serviço voltar. Não há
exceção por cadeira: toda cadeira entra pelo mesmo login e a regra é rastro, não barreira.

DE ONDE A LINHA VEM. O dia que ainda está no disco sai do arquivo. O dia que o corte já tirou de lá sai do banco da
telemetria, que guarda a linha original com as senhas mascaradas.

O RASTRO. Toda leitura grava o evento `leitura_bruto` (incidente, filtros, de onde e quantas linhas saíram) ANTES de
entregar; sem rastro gravado nada é devolvido.

Linha `turno` só sai se o filtro a pega: `--sessao` a pega, `--tool` não (a linha de turno não é giro).

exit: 0 devolveu · 1 nenhuma linha casa · 2 uso, ou card que não existe ou não é de incidente · 3 o rastreador ou o
banco da telemetria não respondeu, ou o rastro não gravou.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import date, datetime
from pathlib import Path

import oplog
import oplog_extracao as extracao
import telemetria_porta
from ajuda.servir import recusar_flag
from cliente_io.recusa import Recusa as RecusaDoVerbo
from cliente_io.recusa import escrever as escrever_recusa

from _metrica import leitura_da_telemetria as telemetria

VERBO = "metrica"
CHAMADA = "ops ler telemetria"    # como quem chama escreve o que aqui dentro é `metrica`
OPCOES = ("--incidente", "--hora", "--sessao", "--tool", "--classe", "--limite", "--resumo")
LIMITE_PADRAO = 50
LIMITE_MAXIMO = 500
MAX_BYTES = 36000          # o que o verbo devolve; a porta corta a saída em 50 KB, calada, e o verbo corta antes e diz
SELO = "incidente"
CODIGOS = {1: "linha-inexistente", 2: "recorte-recusado", 3: "dependencia-sem-resposta"}
COMO_ACHAR_O_CARD = "o card vem de quem investiga: tarefas listar --selo incidente"

_CARD = re.compile(r"(?:(?:\d{4}\.)?0*[1-9]\d*(?:\.inc)?|inc-0*[1-9]\d*)")
_SESSAO = re.compile(r"[0-9a-f-]{1,36}")
_TOOL = re.compile(r"[A-Za-z0-9_.:-]{1,60}")
_FAIXA_DE_HORA = re.compile(r"((?:[01]\d|2[0-3]):[0-5]\d)-((?:[01]\d|2[0-3]):[0-5]\d)")

USO = f"""uso: {VERBO} investigar <AAAA-MM-DD> --incidente <card> [--hora HH:MM-HH:MM] [--sessao <prefixo-ou-id>] [--tool <verbo>] [--classe <c>]
                       [--limite N] [--resumo]
a linha INTEIRA do registro da porta (argumento, erro, identidade, texto do turno), so com um card de incidente:
  --incidente  o card do incidente, em qualquer estado: o numero ou a chave (5484, 2026.5484 ou 2027.0007.inc). Obrigatorio
  --hora       so as linhas dessa faixa, em hora local, com os dois minutos dentro
  --sessao     so as linhas da sessao (prefixo do sessao_id ou ele inteiro); pega tambem a linha `turno`
  --tool       so as chamadas desse verbo; a linha `turno` nao e chamada e nao entra
  --classe     so as chamadas dessa classe: {', '.join(oplog.CLASSES)}
  --limite     teto de linhas devolvidas (padrao {LIMITE_PADRAO}, ate {LIMITE_MAXIMO}); o que casou e ficou de fora e dito
  --resumo     o texto legivel, no lugar do JSON
o dia que ja saiu do disco (35 dias) vem do banco da telemetria, com as senhas mascaradas.
toda leitura grava o rastro (`leitura_bruto`).
exit: 0 devolveu · 1 nenhuma linha casa · 2 uso ou card que nao serve · 3 rastreador, banco ou rastro sem resposta"""


class Recusa(Exception):
    """O ato termina com `codigo` e a mensagem; `caminho` é o que fecha o pedido dentro das regras. `opcao` é a que o
    recorte não conhece."""

    def __init__(self, codigo: int, mensagem: str, caminho=(), opcao: str = ""):
        super().__init__(mensagem)
        self.codigo, self.caminho, self.opcao = codigo, tuple(caminho), opcao


def motivo_da_recusa(oque: object, caminho: tuple | list = ()) -> str:
    """O que não serviu e como fechar o pedido, numa linha, com o recorte escrito como quem chama o escreve."""
    partes = [str(oque), "; ".join(str(c) for c in caminho)]
    return re.sub(rf"\b{VERBO}\b", CHAMADA, ". ".join(p.rstrip(".") for p in partes if p))


def dica_de_argumentos(dia: str) -> str:
    """A linha que `casos` e `eventos` devolvem no lugar do argumento, do erro e do texto do turno."""
    return f"{VERBO} investigar {dia} --incidente <n>"


# --- os argumentos ---------------------------------------------------------------------------------

_OPCOES_VALOR = {
    "--incidente": "incidente",
    "--sessao": "sessao",
    "--tool": "tool",
    "--classe": "classe",
    "--hora": "hora",
    "--limite": "limite",
}


def _extrair_opcoes(argv: list[str]) -> dict:
    args = list(argv)
    valores: dict = {"dia": None, "incidente": None, "sessao": None, "tool": None, "classe": None, "hora": None,
                     "limite": LIMITE_PADRAO, "resumo": False}
    while args:
        a = args.pop(0)
        if a in _OPCOES_VALOR:
            if not args:
                raise Recusa(2, f"{a} pede um valor", [USO.splitlines()[0]])
            valores[_OPCOES_VALOR[a]] = args.pop(0)
        elif a == "--resumo":
            valores["resumo"] = True
        elif a.startswith("-"):
            raise Recusa(2, f"opção desconhecida «{a}»", opcao=a)
        elif valores["dia"] is not None:
            raise Recusa(2, f"argumento a mais «{a}»", [USO.splitlines()[0]])
        else:
            valores["dia"] = a
    return valores


def _validar_dia(dia: str | None, hoje: date) -> str:
    if dia is None:
        raise Recusa(2, "falta o dia", [USO.splitlines()[0], "o dia é obrigatório: a leitura é deliberada, sem padrão"])
    try:
        d = date.fromisoformat(dia)
    except ValueError:
        raise Recusa(2, f"dia inválido «{dia}»", ["o formato é AAAA-MM-DD"]) from None
    if d > hoje:
        raise Recusa(2, f"{dia} ainda não existe (hoje é {hoje.isoformat()})", ["o dia mais novo é hoje"])
    return dia


def _validar_incidente(incidente: str | None) -> str:
    if incidente is None:
        raise Recusa(2, "sem --incidente: a linha inteira só sai com um card de incidente", [
            COMO_ACHAR_O_CARD, f"{VERBO} casos e {VERBO} eventos dão o giro sem conteúdo"])
    if not _CARD.fullmatch(incidente):
        raise Recusa(2, f"--incidente «{incidente}» não é chave de card",
                     ["a forma é o número ou a chave do incidente, como 5484, 2026.5484 ou 2027.0007.inc"])
    return incidente


def _validar_filtros(valores: dict) -> dict:
    sessao, tool, classe, hora = valores["sessao"], valores["tool"], valores["classe"], valores["hora"]
    if sessao is not None:
        sessao = sessao.strip().lower()
        if not _SESSAO.fullmatch(sessao):
            raise Recusa(2, f"--sessao «{sessao}» não é prefixo de sessao_id", ["hex e hífen, até 36 caracteres"])
    if tool is not None and not _TOOL.fullmatch(tool):
        raise Recusa(2, f"--tool «{tool}» não é nome de verbo", ["letras, dígitos e _ . : -"])
    if classe is not None and classe not in oplog.CLASSES:
        raise Recusa(2, f"--classe «{classe}» fora do vocabulário", [f"as classes: {', '.join(oplog.CLASSES)}"])
    try:
        limite = int(valores["limite"])
        if not 1 <= limite <= LIMITE_MAXIMO:
            raise ValueError
    except ValueError:
        raise Recusa(2, f"--limite «{valores['limite']}» fora de 1..{LIMITE_MAXIMO}", ["o teto de linhas devolvidas"]) from None
    if hora is not None:
        faixa = _FAIXA_DE_HORA.fullmatch(hora)
        if faixa is None or faixa.group(1) > faixa.group(2):
            raise Recusa(2, f"--hora «{hora}» não é faixa de hora do dia",
                         ["a forma é HH:MM-HH:MM, da menor para a maior, como 14:30-15:00"])
    return {"sessao": sessao, "tool": tool, "classe": classe, "hora": hora, "limite": limite}


def _argumentos(argv: list[str], hoje: date) -> dict:
    valores = _extrair_opcoes(argv)
    return {
        "dia": _validar_dia(valores["dia"], hoje),
        "incidente": _validar_incidente(valores["incidente"]),
        **_validar_filtros(valores),
        "resumo": valores["resumo"],
    }


def _filtros(a: dict) -> dict:
    return {k: a[k] for k in ("sessao", "tool", "classe", "hora")}


# --- o card do incidente --------------------------------------------------------------------------------

def _tarefas_ler(card: str) -> tuple[int, str, str]:
    """(exit, stdout, stderr) de `tarefas ler <card>`: o mesmo verbo que o resto da casa usa para ler o card."""
    padrao = Path(os.path.realpath(__file__)).parent.parent / "tarefas"
    comando = [os.environ.get("PF_TAREFAS_BIN") or str(padrao), "ler", card, "--json", "--campos", "chave,estado,selos"]
    # O desfecho desta chamada é deste verbo: sem o arquivo dele no ambiente, `tarefas` não grava o seu por cima.
    ambiente = {k: v for k, v in os.environ.items() if k != "PF_DESFECHO_ARQUIVO"}
    try:
        p = subprocess.run(comando, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                           check=False, env=ambiente)
    except subprocess.TimeoutExpired:
        raise Recusa(3, "o rastreador passou de 60 s sem resposta") from None
    except OSError as e:
        raise Recusa(3, f"o verbo do rastreador não executou ({e.strerror})") from None
    return p.returncode, p.stdout, p.stderr


def conferir_incidente(card: str) -> tuple[int, str]:
    """(número, estado) do card, que tem de levar o selo de incidente; o estado não decide nada."""
    saiu, texto, erro = _tarefas_ler(card)
    if saiu == 1:
        raise Recusa(2, f"o card {card} não existe", [COMO_ACHAR_O_CARD])
    if saiu != 0:
        motivo = (erro.strip().splitlines() or ["sem retorno"])[0]
        raise Recusa(3, f"o rastreador não respondeu ao ler o card {card}: {motivo}")
    try:
        dado = json.loads(texto)["dado"]
        chave, estado, selos = str(dado["chave"]), str(dado["estado"]), dado["selos"] or ()
        numero = int(chave.removesuffix(".inc").rpartition(".")[2])
    except (ValueError, KeyError, TypeError):
        raise Recusa(3, f"o rastreador respondeu fora da forma esperada ao ler o card {card}") from None
    if SELO not in selos:
        raise Recusa(2, f"o card {chave} não é de incidente", [COMO_ACHAR_O_CARD])
    return numero, estado


# --- o que casa -----------------------------------------------------------------------------------------

def _hora_local(reg: object) -> str:
    """HH:MM da linha no fuso da porta; vazio quando ela não traz instante legível."""
    ts = reg.get("ts") if isinstance(reg, dict) else None
    try:
        momento = datetime.fromisoformat(str(ts or "").replace("Z", "+00:00"))
    except ValueError:
        return ""
    if momento.tzinfo is not None:
        momento = momento.astimezone(oplog.FUSO)
    return momento.strftime("%H:%M")


def _na_faixa(reg: object, hora: str | None) -> bool:
    if not hora:
        return True
    inicio, fim = hora.split("-")
    return inicio <= _hora_local(reg) <= fim


def _continuacao(a: dict, cortou_por: str | None, regs: list) -> str:
    """Que teto cortou e como ler o resto; vazio quando nada ficou de fora. Sem avanço de minuto entre a primeira e a
    última linha, repetir a faixa traria as mesmas linhas, e a saída é filtrar."""
    if cortou_por is None:
        return ""
    motivo = (f"o limite de {a['limite']} linhas cortou" if cortou_por == "limite" else
              "o tamanho da resposta cortou antes do limite, e subir --limite não traz mais")
    horas = [h for h in map(_hora_local, regs) if h]
    if horas and horas[0] < horas[-1]:
        fim = a["hora"].split("-")[1] if a["hora"] else "23:59"
        return f"{motivo}: continue com --hora {horas[-1]}-{fim}"
    return f"{motivo}: afine com --sessao, --tool ou --classe"


def _casa(sessao: str | None, tool: str | None, classe: str | None, hora: str | None):
    """O predicado das linhas. `--sessao` casa por prefixo e pega qualquer linha da sessão (o turno inclusive);
    `--tool` e `--classe` são do giro, e a linha que não é chamada de verbo não os casa."""
    def casa(reg: dict) -> bool:
        if not _na_faixa(reg, hora):
            return False
        if sessao and not str(reg.get("sessao_id") or "").lower().startswith(sessao):
            return False
        if tool or classe:
            try:
                if extracao.tipo_particao(reg) != "giro":
                    return False
            except extracao.SemTraducao:
                return False
            if tool and reg.get("tool") != tool:
                return False
            if classe and extracao.classe_do_giro(reg) != classe:
                return False
        return True
    return casa


# --- as duas fontes --------------------------------------------------------------------------------------

def _do_bruto(a: dict, numero: int) -> oplog.Inteiras:
    filtros = _filtros(a)
    return oplog.ler_inteiras(a["dia"], incidente=numero, casa=_casa(**filtros), filtros=filtros, limite=a["limite"],
                              max_bytes=MAX_BYTES)


def _registro(texto: str) -> dict | None:
    try:
        reg = json.loads(texto)
    except ValueError:
        return None
    return reg if isinstance(reg, dict) else None


def _da_telemetria(a: dict, numero: int) -> oplog.Inteiras:
    """O dia que o corte tirou do disco, com o mesmo filtro e os mesmos tetos da leitura do arquivo."""
    from conversas.banco import abrir_banco  # aqui, e nao no topo: traz o driver, de que o bruto nao precisa
    try:
        with abrir_banco(telemetria_porta.carregar_config()) as banco:
            originais = telemetria.linhas_originais(banco, a["dia"], a["hora"])
    except telemetria_porta.Falha as f:
        raise Recusa(3, f"o banco da telemetria não respondeu: {f}") from None
    achadas = oplog.Inteiras(a["dia"], ausente=False)
    filtros = _filtros(a)
    achadas.escolher(((n, texto.encode("utf-8"), _registro(texto)) for n, texto in originais), _casa(**filtros),
                     a["limite"], MAX_BYTES)
    # A porta confere este vocabulário, e nele o que não veio do arquivo se chama `particao`.
    achadas.registrada = oplog.registrar_leitura(a["dia"], incidente=numero, origem="particao", filtros=filtros,
                                                 devolvidas=len(achadas.linhas), omitidas=achadas.omitidas)
    return achadas


def _ler(a: dict, numero: int) -> dict:
    fonte, achadas = "bruto", _do_bruto(a, numero)
    if achadas.ausente:
        fonte, achadas = "telemetria", _da_telemetria(a, numero)
    if not achadas.registrada:
        raise Recusa(3, "o rastro da leitura (leitura_bruto) não gravou no disco da porta; nada foi devolvido")
    if not achadas.linhas:
        raise Recusa(1, f"nenhuma linha de {a['dia']} casa com o filtro (fonte: {fonte})")
    lido = {"fonte": fonte, "omitidas": achadas.omitidas, "ha_mais": achadas.omitidas > 0,
            "continuacao": _continuacao(a, achadas.cortou_por, [reg for _, _, reg in achadas.linhas]),
            "linhas": [{"linha_n": n, "evento_id": reg.get("evento_id") or oplog.evento_id_da_linha(a["dia"], n),
                        "linha": reg} for n, _, reg in achadas.linhas]}
    if achadas.ilegiveis:
        lido["linhas_ilegiveis"] = achadas.ilegiveis
    return lido


# --- a saída ---------------------------------------------------------------------------------------------

def _texto(r: dict) -> list[str]:
    linhas = [f"== {VERBO} investigar — {r['dia']} · fonte: {r['fonte']} · incidente #{r['incidente']} "
              f"({r['estado_do_incidente']}) ==",
              f"{r['devolvidas']} linha(s) inteira(s)" + (f" · tem mais; {r['continuacao']}" if r["ha_mais"] else "")
              + " · leitura registrada (leitura_bruto)"]
    for item in r["linhas"]:
        linhas.append(f"-- linha {item['linha_n']} · {item['evento_id']}")
        linhas.append(json.dumps(item["linha"], ensure_ascii=False, indent=2))
    return linhas


def _erro(r: Recusa) -> int:
    onde = f"{CHAMADA} investigar"
    if r.opcao:
        return recusar_flag("ops", "ler", r.opcao, subcomando="telemetria", flags_validas_override=OPCOES,
                            escopo_override=onde)
    return escrever_recusa(RecusaDoVerbo(saida=r.codigo, codigo=CODIGOS[r.codigo], onde=onde, recebido=str(r),
                                         fatos={"motivo": motivo_da_recusa(r, r.caminho)}), verbo="ops", ato="ler")


def investigar(argv: list[str]) -> int:
    if argv and argv[0] in ("-h", "--help", "--ajuda", "ajuda"):
        print(USO)
        return 0
    try:
        a = _argumentos(argv, oplog.hoje_local())
        numero, estado = conferir_incidente(a["incidente"])
        lido = _ler(a, numero)
    except Recusa as r:
        return _erro(r)
    r = {"dia": a["dia"], "fonte": lido.pop("fonte"), "incidente": numero, "estado_do_incidente": estado,
         "filtros": _filtros(a), "limite": a["limite"], "devolvidas": len(lido["linhas"]), **lido,
         "leitura_bruto": "gravada"}
    print("\n".join(_texto(r)) if a["resumo"] else json.dumps(r, ensure_ascii=False, indent=1))
    return 0


main = investigar
