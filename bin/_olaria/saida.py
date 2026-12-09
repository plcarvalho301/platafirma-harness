"""Tradução da resposta HTTP da Olaria para os seis atos legados do verbo `casa`.

Restrita a `recompor`, `renomear`, `apagar`, `transitar`, `nomes` e `gerar` até a
migração desses atos para o escritor único.

Faixa de códigos de saída:
- 0: fez (inclusive repetição de --pedido com mesmo conteúdo)
- 1: não (recusa semântica da régua, versão diferente, pedido com conteúdo diferente)
- 2: uso (ato, flag ou argumento fora da gramática, falta de <versao>, arquivo ilegível)
- 3: dependência (Olaria ou banco fora antes da escrita, falta de variável de ambiente)
- 4: recusa (política de acesso negou)
- 5: indeterminável (prazo estourado ou queda após envio; leva o pedido)
"""
from __future__ import annotations

import json
from dataclasses import dataclass

SEPARADOR = " · "
TETO_RECEBIDO = 160

OK, RECUSOU, ILEGIVEL, FORA, SEM_PERMISSAO, INDETERMINAVEL = 0, 1, 2, 3, 4, 5

_HTTP_OK = 200
_HTTP_BAD_REQUEST = 400
_HTTP_FORBIDDEN = 403
_HTTP_UNPROCESSABLE = 422
_HTTP_SERVICE_UNAVAILABLE = 503


@dataclass
class Saida:
    """Resultado serializado de uma chamada HTTP legada do verbo casa."""

    codigo: int
    stdout: str = ""
    stderr: str = ""


def _limpar(texto: object) -> str:
    return " ".join(str(texto).replace(SEPARADOR, " ; ").splitlines()).strip()


def limitar_recebido(valor: object, teto: int = TETO_RECEBIDO) -> str:
    """Normaliza e limita o campo `recebido` da linha de erro."""
    if valor is None:
        return "(ausente)"
    texto = _limpar(valor if isinstance(valor, str) else repr(valor))
    if not texto:
        return "(vazio)"
    return texto if len(texto) <= teto else texto[: teto - 1] + "…"


def erro_6(
    codigo: str,
    onde: str,
    recebido: object,
    regra: str,
    cura: str,
    proximo: str,
) -> dict:
    """Monta o dicionário de erro no formato fixo de seis campos."""
    return {
        "codigo": codigo,
        "onde": onde,
        "recebido": limitar_recebido(recebido),
        "regra": regra,
        "cura": cura,
        "proximo": proximo or "casa --help",
    }


def linha_de_erro(erro: dict) -> str:
    """Formata um erro em linha única com os seis campos fixos."""
    onde = erro.get("onde") if erro.get("onde") is not None else erro.get("caminho", "")
    recebido = erro["recebido"] if "recebido" in erro else limitar_recebido(erro.get("valor"))
    proximo = erro.get("proximo") or "casa --help"
    return SEPARADOR.join([
        _limpar(erro.get("codigo", "?")),
        _limpar(onde),
        f"recebido: {_limpar(recebido)}",
        f"regra: {_limpar(erro.get('regra', ''))}",
        f"cura: {_limpar(erro.get('cura', ''))}",
        f"proximo: {_limpar(proximo)}",
    ])


def erro_de_uso(
    codigo: str,
    onde: str,
    recebido: object,
    regra: str,
    cura: str,
    proximo: str,
    *,
    como_json: bool = False,
) -> Saida:
    """Constrói saída 2 para erro de uso nos atos legados."""
    d = erro_6(codigo, onde, recebido, regra, cura, proximo)
    if como_json:
        return Saida(ILEGIVEL, _json({"erros": [d], "total": 1}))
    return Saida(ILEGIVEL, _linhas(linha_de_erro(d)))


def _linhas(*partes: str) -> str:
    return "".join(p if p.endswith("\n") else p + "\n" for p in partes if p)


def _json(objeto: dict) -> str:
    return json.dumps(objeto, ensure_ascii=False, default=str, indent=2) + "\n"


def _relatorio(corpo: dict) -> dict:
    interno = corpo.get("relatorio")
    return interno if isinstance(interno, dict) else corpo


def _recusadas(corpo: dict) -> int:
    valor = _relatorio(corpo).get("recusadas", 0)
    return len(valor) if isinstance(valor, (list, tuple)) else int(valor or 0)


def traduzir(
    ato: str,
    status: int,
    corpo: dict,
    *,
    como_json: bool = False,
    fornada: str = "",
) -> Saida:
    """Traduz status e corpo HTTP da Olaria em `Saida` do verbo casa."""
    if status == _HTTP_OK:
        return _fez(ato, corpo, como_json=como_json, fornada=fornada)
    if status == _HTTP_UNPROCESSABLE:
        return _recusou(ato, corpo, como_json=como_json, fornada=fornada)
    erro = corpo.get("erro") or corpo.get("estado") or corpo
    if status == _HTTP_BAD_REQUEST:
        return erro_de_uso(
            "pedido-ilegivel",
            ato,
            erro,
            "O pedido recebido pelo serviço tem forma válida de YAML, identificador e parâmetros.",
            str(corpo.get("cura") or "Confira os argumentos e o arquivo YAML na ajuda do verbo."),
            str(corpo.get("proximo") or f"casa {ato} --help"),
            como_json=como_json,
        )
    if status == _HTTP_FORBIDDEN:
        return Saida(SEM_PERMISSAO, _linhas(linha_de_erro(erro_6(
            "sem-permissao",
            ato,
            "chave/autorizacao",
            "O serviço recusa chamadas sem chave de serviço válida ou sem autorização no par (ato, classe).",
            "Confira a chave de serviço (OLARIA_CHAVE) e a permissão da cadeira para o ato.",
            "casa --help",
        ))))
    if status == _HTTP_SERVICE_UNAVAILABLE:
        depois = f"; o pedido {fornada} está desfeito, e o mesmo --pedido pode ser reenviado" if fornada else ""
        return Saida(FORA, stderr=f"casa: o banco ou o raciocinador não responderam: {erro}{depois}\n")
    return Saida(FORA, stderr=f"casa: o serviço respondeu {status}: {erro}\n")


def _fez_nomes(codigo: int, corpo: dict, id_: str) -> Saida:
    if corpo.get("estado") == "ja-gravada":
        return Saida(codigo, _linhas(id_, "já gravada"))
    linhas_resp = [id_]
    for item in corpo.get("abertas") or []:
        linhas_resp.append(f"aberta: {item.get('termo', '?')} -> {item.get('chave', '?')} ({item.get('origem', '?')})")
    for item in corpo.get("encerradas") or []:
        linhas_resp.append(f"encerrada: {item.get('termo', '?')} -> {item.get('chave', '?')}")
    return Saida(codigo, _linhas(*linhas_resp))


def _fez_apagar(codigo: int, corpo: dict, id_: str) -> Saida:
    if corpo.get("estado") == "ja-gravada":
        return Saida(codigo, _linhas(id_, "já gravada"))
    apagadas = corpo.get("apagadas") or []
    if len(apagadas) > 1:
        resumo = ", ".join(f"{a.get('chave', '?')} ({a.get('classe', '?')})" for a in apagadas)
        return Saida(codigo, _linhas(id_, "apagadas: " + resumo))
    apagada = corpo.get("apagada") or {}
    return Saida(codigo, _linhas(id_, f"apagada: {apagada.get('chave', '?')} ({apagada.get('classe', '?')})"))


def _fez_recompor(codigo: int, corpo: dict, id_: str) -> Saida:
    linhas_g = [id_, _resumo_da_gravacao(corpo)]
    if corpo.get("estado") != "ja-gravada":
        r = _relatorio(corpo)
        versoes = r.get("versoes")
        if isinstance(versoes, dict):
            for item, v in versoes.items():
                linhas_g.append(f"versao: {item} · {v}")
        for aviso in r.get("avisos") or []:
            linhas_g.append(f"aviso: {aviso}")
    return Saida(codigo, _linhas(*linhas_g))


def _fez(ato: str, corpo: dict, *, como_json: bool, fornada: str) -> Saida:
    codigo = RECUSOU if _recusadas(corpo) else OK
    if como_json:
        return Saida(codigo, _json(corpo))
    if ato == "gerar":
        fornada_id = corpo.get("fornada", "?")
        return Saida(codigo, _linhas(f"# shape · fornada {fornada_id} · modelo", str(corpo.get("modelo", ""))))
    id_ = str(fornada or corpo.get("fornada") or "")
    if ato == "renomear":
        if corpo.get("estado") == "ja-gravada":
            return Saida(codigo, _linhas(id_, "já gravada"))
        ren = corpo.get("renomeada") or {}
        return Saida(codigo, _linhas(id_, f"renomeada: {ren.get('de', '?')} -> {ren.get('para', '?')} ({ren.get('classe', '?')})"))
    if ato == "transitar":
        if corpo.get("estado") == "ja-gravada":
            return Saida(codigo, _linhas(id_, "já gravada"))
        tr = corpo.get("transicao") or {}
        de = tr.get("de") or "(inicial)"
        return Saida(codigo, _linhas(
            id_,
            f"transicao: {tr.get('chave', '?')} ({tr.get('classe', '?')}) · {de} -> {tr.get('para', '?')} · {tr.get('evento', '?')}",
        ))
    if ato == "nomes":
        return _fez_nomes(codigo, corpo, id_)
    if ato == "apagar":
        return _fez_apagar(codigo, corpo, id_)
    return _fez_recompor(codigo, corpo, id_)


def _resumo_da_gravacao(corpo: dict) -> str:
    if corpo.get("estado") == "ja-gravada":
        return "já gravada: mesmo YAML"
    r = _relatorio(corpo)
    gravadas, removidas, classes = r.get("gravadas") or [], r.get("removidas") or [], r.get("classes") or []
    partes = [f"recompostas: {r.get('uso', '?')}"]
    if classes:
        partes.append(f"classes: {', '.join(map(str, classes))}")
    partes.append(f"{len(gravadas)} fichas gravadas")
    partes.append(f"{len(removidas)} removidas")
    return SEPARADOR.join(partes)


def _recusou(ato: str, corpo: dict, *, como_json: bool, fornada: str) -> Saida:
    erros = [e for e in corpo.get("erros") or [] if isinstance(e, dict)]
    total = corpo.get("total", len(erros))
    if como_json:
        objeto = {**corpo, "erros": erros, "total": total}
        if fornada or corpo.get("fornada"):
            objeto["fornada"] = fornada or corpo.get("fornada")
        return Saida(RECUSOU, _json(objeto))
    linhas = [linha_de_erro(e) for e in erros]
    for d in corpo.get("dependencias") or []:
        if isinstance(d, dict):
            linhas.append(linha_de_erro(erro_6(
                "dependencia-recusada",
                str(d.get("caminho", "")),
                d.get("depende_de"),
                "Ficha ligada a item recusado no mesmo lote também fica de fora.",
                f"Corrija a ficha {d.get('depende_de')} e reenvie o lote.",
                f"casa ensaiar {ato if ato == 'recompor' else 'criar'} <arquivo.yaml>",
            )))
    gravou = ato == "recompor" and corpo.get("estado") == "gravada-em-parte"
    id_info = f"pedido {fornada or corpo.get('fornada')}; " if (fornada or corpo.get("fornada")) else ""
    nota = (
        f"casa: {id_info}{total} erro(s)"
        + ("; o lote gravou as fichas que passaram" if gravou
           else "; nada gravado" if ato == "recompor" else "")
    )
    return Saida(RECUSOU, _linhas(*linhas), stderr=nota + "\n")


def sem_conexao(url: str, motivo: str) -> Saida:
    """Saída 3 quando o serviço HTTP da Olaria não aceita conexão."""
    return Saida(FORA, stderr=f"casa: o serviço não responde em {url}: {motivo}\n")


def sem_resposta(motivo: str) -> Saida:
    """Saída 3 quando a conexão abre mas a resposta HTTP não chega em leitura."""
    return Saida(FORA, stderr=f"casa: a resposta do serviço não chegou: {motivo}\n")


def desfecho_indeterminavel(ato: str, prazo_s: float, pedido: str, *, como_json: bool = False) -> Saida:
    """Saída 5: envio iniciado perdeu conexão ou estourou prazo; preserva `pedido`."""
    d = erro_6(
        "prazo-estourado",
        ato,
        f"pedido {pedido} após {prazo_s:g} s",
        "Chamada de escrita que perde resposta ou estoura o prazo devolve saída 5 com o pedido para conferência.",
        f"Confira se o pedido {pedido} foi aplicado antes de repetir com --pedido {pedido}.",
        f"casa verificar --pedido {pedido}",
    )
    if como_json:
        return Saida(INDETERMINAVEL, _json({"estado": "indeterminavel", "pedido": pedido, "erros": [d], "total": 1}))
    return Saida(
        INDETERMINAVEL,
        _linhas(linha_de_erro(d)),
        stderr=f"casa: desfecho indeterminável após envio; pedido {pedido}\n",
    )


def ambiente_incompleto(nome: str) -> Saida:
    """Saída 3 quando falta variável obrigatória do ambiente HTTP legado."""
    if nome == "PF_SUJEITO":
        return Saida(
            FORA,
            stderr="casa: falta PF_SUJEITO; a sessão aberta pela porta o traz; tente de novo\n",
        )
    return Saida(FORA, stderr=f"casa: {nome} não está no ambiente: o verbo não chama o serviço sem ela\n")
