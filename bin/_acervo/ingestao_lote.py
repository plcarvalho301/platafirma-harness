#!/usr/bin/env python3
# ingerir — cliente fino da API de lote do acervo
# capacidade: acervo
# dono: dados
# use para: ingestão em lote de obras e páginas wiki datadas
# atos: ato=<pasta> (via --lote) ou pasta do Drive (via --origem); flags --apply, --ate (padrão catalogar), --motor e --ocr (só além de catalogar), --autor, --colecao, --json
import argparse
import csv
import hashlib
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import requests

HARNESS_DIR = str(Path(__file__).resolve().parents[2])
if HARNESS_DIR not in sys.path:
    sys.path.insert(0, HARNESS_DIR)
_BIN_DIR = os.path.join(HARNESS_DIR, "bin")
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)
sys.path.insert(0, os.path.join(HARNESS_DIR, "lib"))
from raizes import instancia  # noqa: E402

try:
    from recuperacao.adaptadores.motor_acervo_rest import BASE as DEFAULT_BASE, TOKEN as DEFAULT_TOKEN
except ImportError:
    from lib import motor_enderecos
    DEFAULT_BASE, DEFAULT_TOKEN = motor_enderecos.api_acervo(), ""

BASE = (os.environ.get("RAG_API_BASE") or DEFAULT_BASE).rstrip("/")
TOKEN = os.environ.get("RAG_API_TOKEN") or DEFAULT_TOKEN

_FANTASMA_EXTS = (
    ".sidecar.json", ".sidecar.yaml", ".sidecar.yml",
    ".manifest", ".csv", ".jsonl", ".ods",
)
_FANTASMA_NAMES = {
    "manifest.json", "manifest.yaml", "inventario.csv", "fila-lote.jsonl",
}
try:
    from bin._ingerir.carga import (classificar_item_arquivo, conferir_manifesto_portao_1, escanear_pasta_triagem,
                                    itens_da_chegada, limpar_staging_entrada, linhas_das_excecoes,
                                    obter_manifesto_rclone)
except ImportError:
    from _ingerir.carga import (classificar_item_arquivo, conferir_manifesto_portao_1, escanear_pasta_triagem,
                                itens_da_chegada, limpar_staging_entrada, linhas_das_excecoes,
                                obter_manifesto_rclone)

_RE_WIKI_DATADO = re.compile(r"^(?:wiki/)?(.+?)@(\d{4}-\d{2}-\d{2})\.md$", re.IGNORECASE)

USO = """uso:
  ingerir (--lote <pasta> | --origem <gdrive:pasta|url> | --drive [<pasta>]) [opções]

Incorporar: sem --ate, o lote para na obra catalogada com a cópia sob guarda.
Com --ate chunk, o --apply encadeia Transcrever (acervo espelhar) obra a obra; com --ate embed|vetor,
encadeia Transcrever, Seccionar (confere a faixa de seção da selada), Indexar (motor <inst> indexar,
que para no gate) e Servir (acervo promover). A obra que um portão barra (espelho não servível,
sem faixa, gate do motor, recusa do promover) para ali, com o portão dito; as outras seguem.

Todo arquivo que entra ganha a ficha no mesmo ato (#3306): o formato lido nos bytes, não no nome. O plano
mostra o que a ficha leu na coluna Formato (um `.pdf` que é JSON sai JSON, um `.pdf` que é GZIP sai GZIP);
`?` é arquivo que o conversor não leu no plano, e o aplicar lê de novo.

opções de fonte (uma das opções):
  --lote <pasta|arquivo> pasta local com arquivos do lote a ingerir, ou um arquivo só (lote de um item)
  --origem <o>           pasta do Drive a espelhar para $PLATAFIRMA_INSTANCIA/var/entrada antes de ingerir;
                         aceita 'gdrive:<caminho>' ou URL drive/.../folders/<ID>
  --drive [<pasta>]      espelha pasta do Drive para staging local (~/AI/entrada/drive-<AAAAMMDD>-<rotulo>)
                         antes de ingerir (default: PlataFirma/entrada); o espelho é recursivo (rclone copy)

opções adicionais:
  --apply                aplica o lote (default: falso, dry-run do plano)
  --ate <degrau>         degrau alvo: catalogar | chunk | embed | vetor (default: catalogar);
                         chunk pára na impressão selada; embed e vetor vão até o ar
  --motor <inst>         instância do motor que indexa (default: rag); só com --ate embed|vetor
  --ocr                  aceito e sem efeito: o espelhar faz OCR na página escaneada
  --semantico            corte semântico por Orçamento de Fronteiras na seção sem heading que
                         estoura o teto; default: false (corte por tamanho)
  --autor <slug>         curador do lote (default: cadeira da sessão ou 'dados')
  --colecao, --bucket <s> coleção do acervo: firma | pessoal (default: firma)
  --json                 emite resultado em formato JSON bruto
  --tabela               emite tabela detalhada de todos os itens (default: resumo sucinto e exceções)
"""


def falha_indeterminavel(erro_ou_resp):
    print("indeterminavel")
    if isinstance(erro_ou_resp, requests.Response):
        try:
            pj = erro_ou_resp.json()
            print(json.dumps(pj, indent=2, ensure_ascii=False))
        except Exception:
            print(json.dumps({
                "type": "about:blank",
                "title": "FonteIndisponivel",
                "status": erro_ou_resp.status_code,
                "detail": erro_ou_resp.text,
            }, indent=2, ensure_ascii=False))
    else:
        print(json.dumps({
            "type": "about:blank",
            "title": "FonteIndisponivel",
            "status": 503,
            "detail": f"Motor acervo indisponível em {BASE}: {erro_ou_resp}",
        }, indent=2, ensure_ascii=False))
    sys.exit(1)


def e_arquivo_fantasma(nome_ou_caminho: str) -> bool:
    nome = os.path.basename(nome_ou_caminho).lower()
    if nome in _FANTASMA_NAMES:
        return True
    return any(nome.endswith(ext) for ext in _FANTASMA_EXTS)


def extrair_classificacao_de_dict(r: dict) -> dict:
    c = {}
    if r.get("titulo"):
        c["titulo"] = r["titulo"]
    if r.get("dominio"):
        c["dominio"] = r["dominio"]
    if r.get("subdominio"):
        c["subdominio"] = r["subdominio"]
    if r.get("especie"):
        c["especie"] = r["especie"]
    concs_raw = r.get("conceitos") or r.get("conceito") or r.get("trata_de")
    if concs_raw:
        concs = [x.strip() for x in re.split(r"[,;]", concs_raw) if x.strip()]
        if concs:
            c["conceitos"] = concs
    if r.get("emitido_por"):
        em = [x.strip() for x in re.split(r"[,;]", r["emitido_por"]) if x.strip()]
        if em:
            c["emitido_por"] = em
    if r.get("publicacao"):
        c["publicacao"] = r["publicacao"]
    if r.get("id_canonico"):
        c["id_canonico"] = r["id_canonico"]
    if r.get("vinculacao"):
        # valor posto por quem classifica no sidecar; a ingestão não o infere de nada
        c["vinculacao"] = r["vinculacao"].strip()
    return c


def ler_sidecar_csv(caminho: str) -> dict[str, dict]:
    resultado = {}
    try:
        with open(caminho, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                r = {k.strip().lower(): (v.strip() if v else "") for k, v in row.items() if k}
                arq = r.get("arquivo")
                if not arq:
                    continue
                classif = extrair_classificacao_de_dict(r)
                resultado[arq] = classif
                resultado[os.path.basename(arq)] = classif
    except Exception as e:
        sys.stderr.write(f"ingerir: aviso: falha ao ler sidecar CSV {caminho}: {e}\n")
    return resultado


def ler_sidecar_ods(caminho: str) -> dict[str, dict]:
    resultado = {}
    NS = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
    TX = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
    try:
        with zipfile.ZipFile(caminho) as z:
            raiz = ET.fromstring(z.read("content.xml"))
        linhas = []
        for t in raiz.iter(f"{NS}table"):
            if t.get(f"{NS}name") != "Classificacao":
                continue
            for row in t.iter(f"{NS}table-row"):
                cel = []
                for c in row.iter(f"{NS}table-cell"):
                    rep = int(c.get(f"{NS}number-columns-repeated", "1"))
                    if rep > 200:
                        break
                    txt = "".join("".join(x.itertext()) for x in c.iter(f"{TX}p"))
                    cel.extend([txt] * rep)
                linhas.append(cel)
            break
        if len(linhas) >= 2:
            cab = [str(c).strip().lower() for c in linhas[0]]
            for cel in linhas[1:]:
                if not any(cel):
                    continue
                r = {cab[i]: (cel[i].strip() if i < len(cel) else "") for i in range(len(cab)) if cab[i]}
                arq = r.get("arquivo")
                if not arq:
                    continue
                classif = extrair_classificacao_de_dict(r)
                resultado[arq] = classif
                resultado[os.path.basename(arq)] = classif
    except Exception as e:
        sys.stderr.write(f"ingerir: aviso: falha ao ler sidecar ODS {caminho}: {e}\n")
    return resultado


def _slug_origem(origem: str) -> str:
    base = origem.split(":", 1)[-1].rstrip("/").split("/")[-1]
    s = re.sub(r"[^a-zA-Z0-9]+", "-", base).strip("-").lower()
    return s or "lote"

def _resolver_gdrive(caminho: str) -> str:
    # aceita 'gdrive:<caminho>' direto, ou uma URL de pasta do Drive
    # (drive/.../folders/<ID>), resolvida a caminho gdrive: por ID.
    m = re.search(r"/folders/([A-Za-z0-9_-]+)", caminho)
    if not m:
        return caminho if caminho.startswith("gdrive:") else f"gdrive:{caminho}"
    fid = m.group(1)
    try:
        r = subprocess.run(
            ["rclone", "lsjson", "--drive-root-folder-id", fid, "gdrive:", "--dirs-only"],
            capture_output=True, text=True, timeout=60, check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        sys.stderr.write(f"ingerir: erro: falha ao resolver pasta do Drive {fid}: {e}\n")
        sys.exit(1)
    if r.returncode != 0:
        sys.stderr.write(f"ingerir: erro: rclone nao resolveu a pasta {fid}: {r.stderr.strip()}\n")
        sys.exit(1)
    # ID resolvido: usa o próprio ID como raiz do remote para o copy
    return f"gdrive,root_folder_id={fid}:"

def _criar_pasta_entrada_limpa(raiz: str | Path, prefixo: str) -> str:
    os.makedirs(raiz, exist_ok=True)
    return tempfile.mkdtemp(prefix=f"{prefixo}-", dir=str(raiz))


def aterrissar_origem(origem: str) -> str:
    # Etapa 1 do runbook ingestao-do-drive, como ato do verbo: espelha uma
    # pasta do Drive para $PLATAFIRMA_INSTANCIA/var/entrada e devolve o caminho local (o --lote).
    remote = _resolver_gdrive(origem)
    slug = _slug_origem(origem)
    data = time.strftime("%Y%m%d")
    entrada = _criar_pasta_entrada_limpa(instancia() / "var" / "entrada", f"drive-{data}-{slug}")
    sys.stderr.write(f"ingerir: espelhando {origem} -> {entrada}\n")
    try:
        r = subprocess.run(
            ["rclone", "copy", remote, entrada, "--drive-acknowledge-abuse"],
            capture_output=True, text=True, timeout=1800, check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        sys.stderr.write(f"ingerir: erro: rclone copy falhou: {e}\n")
        sys.exit(1)
    if r.returncode != 0:
        sys.stderr.write(f"ingerir: erro: rclone copy falhou ({r.returncode}): {r.stderr.strip()}\n")
        sys.exit(1)

    # PORTÃO 1 antes de ingerir (#4120)
    try:
        manifesto = obter_manifesto_rclone(remote)
        ok_p1, motivo_p1 = conferir_manifesto_portao_1(manifesto, entrada)
        if not ok_p1:
            sys.stderr.write(f"ingerir: erro: {motivo_p1}\n")
            sys.exit(1)
        sys.stderr.write(f"ingerir: {motivo_p1}\n")
    except Exception as e:
        sys.stderr.write(f"ingerir: erro: PORTÃO 1 falhou: {e}\n")
        sys.exit(1)

    return entrada

def aterrissar_drive(pasta: str | None) -> str:
    # 1. Pasta-alvo default = PlataFirma/entrada quando --drive vem sem argumento.
    #    Com argumento, usa o caminho passado.
    alvo = (pasta or "").strip() or "PlataFirma/entrada"
    if alvo.startswith("gdrive:"):
        alvo = alvo[len("gdrive:"):].strip() or "PlataFirma/entrada"
    remote = _resolver_gdrive(alvo)
    rotulo = _slug_origem(alvo)
    data = time.strftime("%Y%m%d")
    # PF_ENTRADA_RAIZ só existe para o teste não escrever no staging real; sem ela, ~/AI/entrada.
    staging_raiz = os.environ.get("PF_ENTRADA_RAIZ") or os.path.expanduser("~/AI/entrada")
    staging = _criar_pasta_entrada_limpa(staging_raiz, f"drive-{data}-{rotulo}")
    sys.stderr.write(f"ingerir: espelhando {remote} -> {staging}\n")
    try:
        # copy descendo em subpastas (#4120 item 1; rclone sync sai do verbo)
        r_copy = subprocess.run(
            ["rclone", "copy", remote, staging, "--drive-acknowledge-abuse", "-P"],
            capture_output=True, text=True, timeout=1800, check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        sys.stderr.write(f"ingerir: erro: rclone copy falhou: {e}\n")
        sys.exit(1)
    if r_copy.returncode != 0:
        sys.stderr.write(f"ingerir: erro: rclone copy falhou ({r_copy.returncode}): {r_copy.stderr.strip()}\n")
        sys.exit(1)

    # PORTÃO 1 antes de ingerir (#4120)
    try:
        manifesto = obter_manifesto_rclone(remote)
        ok_p1, motivo_p1 = conferir_manifesto_portao_1(manifesto, staging)
        if not ok_p1:
            sys.stderr.write(f"ingerir: erro: {motivo_p1}\n")
            sys.exit(1)
        sys.stderr.write(f"ingerir: {motivo_p1}\n")
    except Exception as e:
        sys.stderr.write(f"ingerir: erro: PORTÃO 1 falhou: {e}\n")
        sys.exit(1)

    return staging

def escanear_pasta(pasta: str) -> tuple[list[tuple[str, str]], dict[str, dict]]:
    # Arquivo único (débito 331 do balde #2856): o caminho nomeado é o lote. Quem aponta para um
    # arquivo diz que ele é a obra, então não passa pelo filtro de fantasma nem lê sidecar vizinho.
    if os.path.isfile(pasta):
        return [(os.path.basename(pasta), pasta)], {}
    sidecars = {}
    arquivos_conteudo = []

    for raiz, _, arqs in os.walk(pasta):
        for a in sorted(arqs):
            if a.startswith("."):
                continue
            fp = os.path.join(raiz, a)
            low = a.lower()
            if low.endswith(".csv"):
                sidecars.update(ler_sidecar_csv(fp))
            elif low.endswith(".ods"):
                sidecars.update(ler_sidecar_ods(fp))

    for raiz, dirs, arqs in os.walk(pasta):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for a in sorted(arqs):
            if a.startswith("."):
                continue
            if e_arquivo_fantasma(a):
                continue
            fp = os.path.join(raiz, a)
            rel = os.path.relpath(fp, pasta).replace(os.sep, "/")
            arquivos_conteudo.append((rel, fp))

    return arquivos_conteudo, sidecars


def extrair_titulo_de_md(caminho: str) -> str | None:
    try:
        with open(caminho, "r", encoding="utf-8", errors="replace") as f:
            for _ in range(15):
                linha = f.readline()
                if not linha:
                    break
                s = linha.strip()
                if s.startswith("# ") and not s.startswith("##"):
                    t = s.lstrip("#").strip()
                    if t:
                        return t
    except Exception:
        pass
    return None


def subir_objeto(caminho: str, sha256: str, colecao: str, headers: dict) -> None:
    tam = os.path.getsize(caminho)
    ct = mimetypes.guess_type(caminho)[0]
    if caminho.lower().endswith(".md"):
        ct = "text/markdown"
    elif caminho.lower().endswith(".pdf"):
        ct = "application/pdf"
    elif caminho.lower().endswith((".djvu", ".djv")):
        ct = "image/vnd.djvu"
    if not ct:
        ct = "application/octet-stream"

    h = {
        **headers,
        "Content-Length": str(tam),
        "Content-Type": ct,
    }
    url = f"{BASE}/acervo/objetos/{sha256}?colecao={urllib.parse.quote(colecao)}"
    try:
        with open(caminho, "rb") as f:
            resp = requests.put(url, data=f, headers=h)
    except requests.exceptions.RequestException as e:
        falha_indeterminavel(e)

    if resp.status_code not in (201, 204):
        if resp.status_code >= 500:
            falha_indeterminavel(resp)
        sys.stderr.write(f"ingerir: erro ao subir objeto {sha256} ({resp.status_code}): {resp.text}\n")
        sys.exit(1)


def descrever_ficha(item: dict) -> str:
    """O que a ficha do arquivo leu nos bytes (#3306), numa célula: formato, versão, páginas e quantas
    pedem OCR. Item sem portão `ficha` (já ingerido, reprovado) fica em `-`; ficha que o conversor não leu
    no plano, em `?` (o aplicar lê de novo)."""
    for p in item.get("portoes") or []:
        if p.get("portao") != "ficha":
            continue
        ficha = p.get("ficha")
        if not ficha:
            return "?"
        nome = ficha.get("formato") or "desconhecido"
        partes = [f"{nome} {ficha['versao']}" if ficha.get("versao") else nome]
        if ficha.get("paginas") is not None:
            partes.append(f"{ficha['paginas']}p")
        if ficha.get("paginas_ocr"):
            partes.append(f"{ficha['paginas_ocr']} OCR")
        return " · ".join(partes)
    return "-"

def formatar_tabela_plano(lote: dict) -> str:
    linhas = []
    resumo = lote.get("resumo", {})
    total = len(lote.get("itens", []))
    linhas.append(f"Plano de Ingestão: lote {lote.get('id')} (dry-run)")
    linhas.append(f"Autor: {lote.get('autor')} · Motor: {lote.get('motor') or '-'} · Até: {lote.get('ate')} · OCR: {lote.get('ocr')} · Coleção: {lote.get('colecao')}")
    linhas.append(f"Resumo: total={total} | criar={resumo.get('criar', 0)} | edicao={resumo.get('edicao', 0)} | ja_ingerido={resumo.get('ja_ingerido', 0)} | bloqueada={resumo.get('bloqueada', 0)} | reprovado={resumo.get('reprovado', 0)}")
    linhas.append("")
    linhas.append(f"{'#':<3} {'Arquivo':<40} {'Formato (ficha)':<24} {'Exposição':<10} {'Título':<40} {'Veredito':<14} {'Portões / Detalhe'}")
    linhas.append("-" * 160)
    for it in lote.get("itens", []):
        pos = str(it.get("posicao", 0))
        arq = it.get("arquivo") or "-"
        if len(arq) > 38:
            arq = arq[:35] + "..."
        tit = it.get("titulo") or "-"
        if len(tit) > 38:
            tit = tit[:35] + "..."
        ver = it.get("veredito") or "-"
        exp = it.get("exposicao") or "-"
        detalhes = []
        for p in it.get("portoes", []):
            if p.get("resultado") != "aprovado":
                # o motivo da recusa (#3307): a obra que já tem o arquivo, o formato que os bytes dizem
                motivo = f" — {p['detail']}" if p.get("detail") else ""
                detalhes.append(f"{p.get('portao')}:{p.get('title', p.get('resultado'))}{motivo}")
        if detalhes:
            det = "; ".join(detalhes)
        elif it.get("portao_parada"):
            det = f"para em: {it['portao_parada']}"
        else:
            det = "todos aprovados"
        fmt = descrever_ficha(it)
        if len(fmt) > 22:
            fmt = fmt[:21] + "…"
        linhas.append(f"{pos:<3} {arq:<40} {fmt:<24} {exp:<10} {tit:<40} {ver:<14} {det}")
    return "\n".join(linhas)


def formatar_tabela_aplicado(lote: dict) -> str:
    linhas = []
    resumo = lote.get("resumo", {})
    total = len(lote.get("itens", []))
    feito = resumo.get("feito", 0)
    falhou = resumo.get("falhou", 0)
    bloqueada = resumo.get("bloqueada", 0)
    edicao = resumo.get("edicao", 0)
    pulado = sum(1 for it in lote.get("itens", []) if it.get("estado") in ("pulado", "parado"))
    linhas.append(f"Execução de Ingestão: lote {lote.get('id')}")
    linhas.append(f"Estado: {lote.get('estado')} · Autor: {lote.get('autor')} · Motor: {lote.get('motor') or '-'} · Até: {lote.get('ate')}")
    linhas.append(f"Resumo: total={total} | feito={feito} | edicao={edicao} | bloqueada={bloqueada} | pulado={pulado} | falhou={falhou}")
    linhas.append("")
    linhas.append(f"{'#':<3} {'Arquivo':<40} {'Título':<45} {'Veredito':<12} {'Estado':<12} {'Degrau':<12} {'Detalhe'}")
    linhas.append("-" * 145)
    for it in lote.get("itens", []):
        pos = str(it.get("posicao", 0))
        arq = it.get("arquivo") or "-"
        if len(arq) > 38:
            arq = arq[:35] + "..."
        tit = it.get("titulo") or "-"
        if len(tit) > 43:
            tit = tit[:40] + "..."
        ver = it.get("veredito") or "-"
        est = it.get("estado") or "-"
        deg = it.get("degrau_alcancado") or "-"
        det = ""
        if it.get("problem"):
            det = it["problem"].get("detail") or it["problem"].get("title") or str(it["problem"])
        elif it.get("portoes"):
            for p in it["portoes"]:
                if p.get("resultado") != "aprovado":
                    det = f"{p.get('title', p.get('portao'))}: {p.get('detail', '')}"
                    break
        linhas.append(f"{pos:<3} {arq:<40} {tit:<45} {ver:<12} {est:<12} {deg:<12} {det}")
    return "\n".join(linhas)


def formatar_resumo_veredito_e_excecoes(lote: dict, fase: str = "plano") -> str:
    linhas = []
    resumo = lote.get("resumo", {})
    total = len(lote.get("itens", []))
    if fase == "plano":
        linhas.append(f"Plano de Ingestão: lote {lote.get('id')} (dry-run)")
        linhas.append(f"Autor: {lote.get('autor')} · Motor: {lote.get('motor') or '-'} · Até: {lote.get('ate')} · OCR: {lote.get('ocr')} · Coleção: {lote.get('colecao')}")
        linhas.append(f"Resumo: total={total} | criar={resumo.get('criar', 0)} | edicao={resumo.get('edicao', 0)} | ja_ingerido={resumo.get('ja_ingerido', 0)} | bloqueada={resumo.get('bloqueada', 0)} | reprovado={resumo.get('reprovado', 0)}")
    else:
        feito = resumo.get("feito", 0)
        falhou = resumo.get("falhou", 0)
        bloqueada = resumo.get("bloqueada", 0)
        edicao = resumo.get("edicao", 0)
        pulado = sum(1 for it in lote.get("itens", []) if it.get("estado") in ("pulado", "parado"))
        linhas.append(f"Execução de Ingestão: lote {lote.get('id')}")
        linhas.append(f"Estado: {lote.get('estado')} · Autor: {lote.get('autor')} · Motor: {lote.get('motor') or '-'} · Até: {lote.get('ate')}")
        linhas.append(f"Resumo: total={total} | feito={feito} | edicao={edicao} | bloqueada={bloqueada} | pulado={pulado} | falhou={falhou}")

    excecoes = []
    for it in lote.get("itens", []):
        ver = it.get("veredito")
        est = it.get("estado")
        if ver in ("reprovado", "bloqueada", "ja_ingerido", "auxiliar", "sem_leitor", "vazio", "json_comum") or est in ("pulado", "parado", "falhou"):
            arq = it.get("arquivo") or "-"
            detalhes = []
            for p in it.get("portoes", []):
                if p.get("resultado") != "aprovado":
                    motivo = f" — {p['detail']}" if p.get("detail") else ""
                    detalhes.append(f"{p.get('portao')}:{p.get('title', p.get('resultado'))}{motivo}")
            if it.get("problem"):
                det = it["problem"].get("detail") or it["problem"].get("title") or str(it["problem"])
                detalhes.append(det)
            det_str = "; ".join(detalhes) if detalhes else (est or ver)
            excecoes.append(f"  [{ver or est}] {arq}: {det_str}")

    if excecoes:
        linhas.append("")
        linhas.append("Exceções e recusas:")
        linhas.extend(excecoes)
    if fase == "plano":
        paradas = [
            f"  {it.get('arquivo') or '-'}: exposição {it.get('exposicao') or '-'} · para em: {it.get('portao_parada') or '-'}"
            for it in lote.get("itens", [])
            if it.get("exposicao") or it.get("portao_parada")
        ]
        if paradas:
            linhas.append("")
            linhas.append("Exposição e portão de parada:")
            linhas.extend(paradas)
    return "\n".join(linhas)


def registrar_chegada_da_carga(pasta: str, lote_id: str, sidecars: dict, headers: dict, registrar: bool) -> list[str]:
    """A triagem da pasta (itens 3 a 5): o que chegou e o que ficou de fora vai a `POST /acervo/chegada` (só com
    --apply: o plano não grava), com a classificação da planilha presa ao sha256. Devolve as linhas das exceções.
    A chegada não barra o lote: falha aqui vira aviso."""
    try:
        obras, excecoes, _ = escanear_pasta_triagem(pasta)
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"ingerir: aviso: a triagem da chegada falhou ({e}); o lote segue\n")
        return []
    if registrar:
        itens = itens_da_chegada(obras, excecoes, sidecars)
        if itens:
            try:
                r = requests.post(f"{BASE}/acervo/chegada", json={"lote_id": lote_id, "itens": itens},
                                  headers=headers, timeout=120)
                if r.status_code >= 400:
                    sys.stderr.write(f"ingerir: aviso: a chegada não registrou ({r.status_code}): {r.text[:200]}\n")
                else:
                    recusados = (r.json() or {}).get("recusados") or []
                    for rec in recusados:
                        sys.stderr.write(f"ingerir: aviso: chegada recusou {rec.get('sha256') or rec.get('item')}: "
                                         f"{rec.get('motivo')}\n")
            except (requests.exceptions.RequestException, ValueError) as e:
                sys.stderr.write(f"ingerir: aviso: a chegada não registrou ({type(e).__name__}); o lote segue\n")
    return linhas_das_excecoes(excecoes)


def mostrar_excecoes_da_carga(linhas: list[str], como_json: bool) -> None:
    """No `--json` a saída de dados fica pura: a lista vai para o stderr."""
    if linhas:
        destino = sys.stderr if como_json else sys.stdout
        print("\n".join(linhas), file=destino)


def calcular_sha256_pasta(pasta: str) -> str:
    if os.path.isfile(pasta):
        with open(pasta, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    h = hashlib.sha256()
    entradas = []
    for raiz, dirs, arqs in os.walk(pasta):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for a in arqs:
            if a.startswith("."):
                continue
            fp = os.path.join(raiz, a)
            rel = os.path.relpath(fp, pasta).replace(os.sep, "/")
            entradas.append((rel, fp))
    for rel, fp in sorted(entradas):
        with open(fp, "rb") as f:
            h_arq = hashlib.sha256(f.read()).hexdigest()
        h.update(f"{rel}:{h_arq}\n".encode("utf-8"))
    return h.hexdigest()


# --- encadear os estágios depois de Incorporar --------------------------------------------
# `--ate chunk` vai até Transcrever (impressão selada); `--ate embed|vetor` vai até o ar: espelha
# (`acervo espelhar`), confere a faixa de seção, indexa até o gate (`motor indexar`, que não promove) e
# põe no ar (`acervo promover`, que refaz o gate). Cada obra anda sozinha: a que um portão barra para
# ali, com o portão dito, e as outras seguem. Os atos são os verbos da casa, não cópia.

_ESTADOS_FIM_INDEXACAO = {"concluido", "interrompido"}


def _bin_verbo(nome: str) -> str:
    return os.environ.get(f"PF_BIN_{nome.upper()}") or os.path.join(HARNESS_DIR, "bin", nome)


def _roda_verbo(argv: list[str], timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", f"passou de {timeout} s")
    except OSError as e:
        return subprocess.CompletedProcess(argv, 127, "", str(e))


def _primeira_linha(texto: str) -> str:
    for l in (texto or "").splitlines():
        if l.strip():
            return l.strip()
    return ""


def espelhar_obra(obra_id: str) -> tuple[str | None, str]:
    """`acervo espelhar biblioteca obra <id> --apply`. Devolve (impressão selada, julgamento) ou
    (None, o motivo de ter parado)."""
    r = _roda_verbo([_bin_verbo("acervo"), "espelhar", "biblioteca", "obra", obra_id, "--apply"], 1800)
    if r.returncode != 0:
        return None, f"Transcrever: {_primeira_linha(r.stderr) or _primeira_linha(r.stdout) or f'exit {r.returncode}'}"
    impressao, julgamento = None, ""
    for l in r.stdout.splitlines():
        s = l.strip()
        m = re.match(r"impressão\s*:\s*([0-9a-f-]{36})\s+selada", s)
        if m:
            impressao = m.group(1)
        if s.startswith("novo") and "·" in s:
            julgamento = s.rsplit("·", 1)[-1].strip()
    if not impressao:
        return None, "Transcrever: o espelhar não devolveu impressão selada"
    if not julgamento.startswith("servível"):
        return None, f"Transcrever: espelho {julgamento or 'sem julgamento'} (régua 6: só espelho servível entra no ar); impressão {impressao} selada"
    return impressao, julgamento


def _json_do_verbo(r: subprocess.CompletedProcess) -> dict | None:
    try:
        dado = json.loads(r.stdout)
    except ValueError:
        return None
    return dado if isinstance(dado, dict) else None


def _plano_do_motor(base: list[str], obras: list[str]) -> tuple[dict | None, str]:
    """`motor <inst> indexar biblioteca --obra … --json`, sem --apply: o plano, que não escreve nada.
    Devolve (plano, "") ou (None, o motivo de não ter vindo)."""
    r = _roda_verbo(base + ["--obra", ",".join(obras), "--json"], 300)
    if r.returncode != 0:
        return None, _primeira_linha(r.stderr) or f"exit {r.returncode}"
    plano = _json_do_verbo(r)
    if plano is None:
        return None, "o motor não devolveu o plano"
    return plano, ""


def conferir_faixas(seladas: dict[str, str], motor: str, titulos: dict[str, str]) -> dict[str, str]:
    """Seccionar (etapa 5): a selada só entra no lote do motor com a faixa de seção marcada. O plano do motor
    lista em `sem_faixa` a que ficou sem; a cadeia marca (`acervo curar biblioteca --marcar-secoes`), avisa que a
    selagem não marcou e confere de novo, uma vez. Devolve {obra: motivo} das que seguem sem faixa."""
    if not seladas:
        return {}
    base = [_bin_verbo("motor"), motor, "indexar", "biblioteca"]
    plano, erro = _plano_do_motor(base, list(seladas))
    if plano is None:
        return {o: f"Seccionar: não consegui conferir a faixa ({erro})" for o in seladas}
    sem_faixa = [s for s in plano.get("sem_faixa") or [] if s.get("obra_id") in seladas]
    if not sem_faixa:
        return {}
    retornos = {}
    for s in sem_faixa:
        obra = s["obra_id"]
        sys.stderr.write(f"ingerir: Seccionar: a selagem não marcou a seção de {titulos.get(obra) or obra}; marcada pela cadeia\n")
        r = _roda_verbo([_bin_verbo("acervo"), "curar", "biblioteca", "--marcar-secoes", "--impressao",
                         s["impressao_id"], "--apply"], 600)
        retornos[obra] = (_primeira_linha(r.stderr) or _primeira_linha(r.stdout)) if r.returncode else _primeira_linha(r.stdout)
    plano, erro = _plano_do_motor(base, list(retornos))
    if plano is None:
        return {o: f"Seccionar: não consegui conferir a faixa depois da marcação ({erro})" for o in retornos}
    seguem = {s.get("obra_id") for s in plano.get("sem_faixa") or []}
    return {o: f"Seccionar: sem faixa depois da marcação ({retornos[o] or 'sem retorno'})" for o in retornos if o in seguem}


def indexar(obras: list[str], motor: str, autor: str) -> dict[str, str]:
    """`motor <inst> indexar biblioteca --obra … --apply` (sem --promover: o motor para no gate) e o relatório
    até o lote fechar. Devolve {obra: motivo} das que o motor não deixou com o índice aprovado."""
    if not obras:
        return {}
    base = [_bin_verbo("motor"), motor, "indexar", "biblioteca"]
    r = _roda_verbo(base + ["--obra", ",".join(obras), "--autor", autor, "--apply", "--json"], 600)
    if r.returncode != 0:
        if "LoteEmAndamento" in (r.stderr or "") + (r.stdout or ""):
            motivo = "Indexar: há outro lote no motor; rodar de novo quando ele fechar"
        else:
            motivo = f"Indexar: {_primeira_linha(r.stderr) or f'exit {r.returncode}'}"
        return {o: motivo for o in obras}
    aplicado = _json_do_verbo(r)
    if aplicado is None:
        return {o: "Indexar: o motor não devolveu o lote" for o in obras}
    lote = aplicado.get("lote")
    if not lote:
        return {}  # modo: nada — nada a embedar, o índice já está pronto; quem decide é o acervo promover
    sys.stderr.write(f"ingerir: Indexar: lote {lote} no motor {motor}\n")
    rel = _acompanhar_lote(base, lote)
    if rel is None:
        motivo = f"Indexar: lote {lote} ainda rodando; acompanhar com motor {motor} indexar biblioteca --relatorio {lote}"
        return {o: motivo for o in obras}
    return _barradas_do_relatorio(obras, rel, lote)


def _acompanhar_lote(base: list[str], lote: str) -> dict | None:
    """`motor <inst> indexar biblioteca --relatorio <lote> --json` até o lote sair de `aplicando`. Devolve o
    relatório, ou None se o prazo (PF_INGERIR_PRAZO_INDEXAR) acabou com o lote ainda rodando."""
    limite = time.time() + int(os.environ.get("PF_INGERIR_PRAZO_INDEXAR", "3600"))
    while time.time() < limite:
        rr = _roda_verbo(base + ["--relatorio", lote, "--json"], 300)
        rel = _json_do_verbo(rr) if rr.returncode == 0 else None
        if rel and rel.get("estado") in _ESTADOS_FIM_INDEXACAO:
            return rel
        time.sleep(float(os.environ.get("PF_INGERIR_PASSO", "5")))
    return None


def _barradas_do_relatorio(obras: list[str], rel: dict, lote: str) -> dict[str, str]:
    """Do relatório do lote: {obra: motivo} das que não ficaram `indexada` com o gate aprovado. A obra fora de
    `itens` tinha o índice pronto; o gate dela é do `acervo promover`."""
    por_obra = {it.get("obra_id"): it for it in rel.get("itens") or []}
    barradas = {}
    for o in obras:
        it = por_obra.get(o)
        if not it or (it.get("estado") == "indexada" and (it.get("gate") or {}).get("aprovado")):
            continue
        if it.get("estado") == "pendente":
            motivo = rel.get("problema") or f"lote {rel.get('estado')} antes desta obra"
        else:
            motivo = it.get("problema") or (it.get("gate") or {}).get("motivo") or "gate do motor reprovado"
        barradas[o] = f"Indexar: {motivo} (lote {lote})"
    return barradas


def promover(obra: str, impressao: str) -> tuple[bool, str]:
    """Servir (etapa 9): `acervo promover biblioteca obra <obra> --impressao <id> --json`. O gate é do acervo
    (refaz o gate no motor antes de promover). "No ar" só com a impressão pedida promovida e, na marcação
    `transcrita e indexada`, ao menos um índice no ar. Devolve (no ar, destino ou motivo)."""
    r = _roda_verbo([_bin_verbo("acervo"), "promover", "biblioteca", "obra", obra, "--impressao", impressao, "--json"], 600)
    if r.returncode != 0:
        return False, f"Servir: {_primeira_linha(r.stderr) or _primeira_linha(r.stdout) or f'exit {r.returncode}'}"
    dado = _json_do_verbo(r) or {}
    if (dado.get("promovida") or {}).get("id") != impressao:
        return False, f"Servir: o acervo não devolveu a impressão {impressao} promovida"
    marcacao = dado.get("marcacao") or ""
    if marcacao == "transcrita e indexada" and not dado.get("indices_promovidos"):
        return False, "Servir: impressão no ar sem índice"
    return True, "no ar (texto, sem índice)" if marcacao == "transcrita" else "no ar"


def encadear_estagios(lote: dict, ate: str, motor: str, autor: str) -> dict[str, str]:
    """Depois do lote aplicado: Transcrever e, além de chunk, Indexar e pôr no ar. Imprime o
    destino de cada obra e devolve {obra: portão} das que pararam antes do alvo."""
    titulos = {it["obra_id"]: it.get("titulo") or it.get("arquivo") or it["obra_id"]
               for it in lote.get("itens", []) if it.get("obra_id") and it.get("estado") == "feito"}
    barradas, seladas, destinos = {}, {}, {}
    for i, obra in enumerate(titulos, 1):
        sys.stderr.write(f"ingerir: Transcrever {i}/{len(titulos)}: {titulos[obra][:60]}\n")
        impressao, nota = espelhar_obra(obra)
        if impressao:
            seladas[obra] = impressao
        else:
            barradas[obra] = nota
    if ate != "chunk":
        barradas.update(conferir_faixas(seladas, motor, titulos))
        barradas.update(indexar([o for o in seladas if o not in barradas], motor, autor))
        for obra, impressao in seladas.items():
            if obra in barradas:
                continue
            sys.stderr.write(f"ingerir: Servir: {titulos[obra][:60]}\n")
            no_ar, destino = promover(obra, impressao)
            if no_ar:
                destinos[obra] = destino
            else:
                barradas[obra] = destino
    alvo = "selada" if ate == "chunk" else "no ar"
    print("")
    print(f"Estágios depois de Incorporar: {len(titulos) - len(barradas)} de {len(titulos)} {alvo}")
    for obra, titulo in titulos.items():
        estado = barradas.get(obra) or destinos.get(obra) or alvo
        print(f"  {obra}  {titulo[:45]:<45}  {estado}")
    return barradas


# --- atos atômicos de pipeline:ingestao (lote entrada / lote incorporar) ---

_BLOCO_LEITURA_BYTES = 65536
_TETO_RECOMENDADO_OBRAS = 50
_COLECOES_VALIDAS = ("firma", "pessoal")
_ORIGEM_PADRAO_DRIVE = "https://drive.google.com/drive/folders/1k8MlHOkqo3co8nEVJhVUmCdW4xTOsLnW"
_REGRA_PIPELINE_INGESTAO = "configuracao:ingestao"
_ESTADOS_FIM_LOTE = ("concluido", "falhou", "cancelado")
_VEREDITOS_EXCECAO = ("reprovado", "bloqueada", "ja_ingerido", "auxiliar", "sem_leitor", "vazio", "json_comum")


def _normalizar_colecao(valor: str | None) -> str:
    limpo = (valor or "").strip()
    if not limpo or limpo == "{colecao}":
        return "firma"
    return limpo


def _normalizar_origem(valor: str | None) -> str:
    limpo = (valor or "").strip()
    if not limpo or limpo == "{origem}":
        return _ORIGEM_PADRAO_DRIVE
    return limpo


def _recusar_atomico(
    saida: int,
    codigo: str,
    onde: str,
    recebido: str,
    cura: str,
    proximo: str = "acervo ingerir --help",
    fatos: dict | None = None,
) -> None:
    from cliente_io.recusa import Recusa, escrever_lista

    fatos_eff = dict(fatos) if fatos else {}
    if cura and "motivo" not in fatos_eff:
        fatos_eff["motivo"] = cura
    sys.exit(escrever_lista([Recusa(
        saida=saida,
        codigo=codigo,
        onde=onde,
        recebido=recebido,
        regra=_REGRA_PIPELINE_INGESTAO,
        cura=cura,
        proximo=proximo,
        fatos=fatos_eff,
    )], verbo="acervo", ato="ingerir"))


def _eh_origem_drive(origem: str) -> bool:
    return (
        origem.startswith(("gdrive:", "http://", "https://"))
        or bool(re.search(r"/folders/[A-Za-z0-9_-]+", origem))
    )


def _headers_api() -> dict[str, str]:
    return {"authorization": f"Bearer {TOKEN}"} if TOKEN else {}


def _content_type_arquivo(caminho: str) -> str:
    ct = mimetypes.guess_type(caminho)[0]
    low = caminho.lower()
    if low.endswith(".md"):
        return "text/markdown"
    if low.endswith(".pdf"):
        return "application/pdf"
    if low.endswith((".djvu", ".djv")):
        return "image/vnd.djvu"
    return ct or "application/octet-stream"


def _resolver_autor(autor_flag: str | None) -> str:
    if autor_flag and autor_flag.strip():
        return autor_flag.strip()
    cad = os.environ.get("PF_CADEIRA", "").strip().lower()
    if cad:
        return cad.removeprefix("claudinho-").removeprefix("claudinha-")
    return "dados"


def _sha256_streaming(caminho: str) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with open(caminho, "rb") as f:
        while bloco := f.read(_BLOCO_LEITURA_BYTES):
            h.update(bloco)
            total += len(bloco)
    return h.hexdigest(), total


def _escanear_pasta_passe_unico(
    pasta: str,
) -> tuple[list[dict], list[dict], dict[str, dict], str]:
    if os.path.isfile(pasta):
        sha, sz = _sha256_streaming(pasta)
        nome = os.path.basename(pasta)
        estado, motivo = classificar_item_arquivo(nome, sz)
        info = {
            "rel": nome, "caminho": pasta, "nome": nome, "pasta_origem": "",
            "sha256": sha, "tamanho": sz, "estado": estado, "motivo": motivo,
        }
        if estado == "chegado":
            return [info], [], {}, sha
        return [], [info], {}, sha

    obras: list[dict] = []
    excecoes: list[dict] = []
    sidecars: dict[str, dict] = {}
    entradas_hash: list[tuple[str, str]] = []

    for raiz, dirs, arqs in os.walk(pasta):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for a in sorted(arqs):
            if a.startswith("."):
                continue
            fp = os.path.join(raiz, a)
            rel = os.path.relpath(fp, pasta).replace(os.sep, "/")
            pasta_origem = os.path.dirname(rel)
            sha, sz = _sha256_streaming(fp)
            entradas_hash.append((rel, sha))
            low = a.lower()
            if low.endswith(".csv"):
                sidecars.update(ler_sidecar_csv(fp))
            elif low.endswith(".ods"):
                sidecars.update(ler_sidecar_ods(fp))
            estado, motivo = classificar_item_arquivo(a, sz)
            info = {
                "rel": rel, "caminho": fp, "nome": a, "pasta_origem": pasta_origem,
                "sha256": sha, "tamanho": sz, "estado": estado, "motivo": motivo,
            }
            if estado == "chegado":
                obras.append(info)
            else:
                excecoes.append(info)

    h_pasta = hashlib.sha256()
    for rel, sha in sorted(entradas_hash):
        h_pasta.update(f"{rel}:{sha}\n".encode("utf-8"))
    return obras, excecoes, sidecars, h_pasta.hexdigest()


def _resolver_gdrive_atomico(origem: str) -> str:
    m = re.search(r"/folders/([A-Za-z0-9_-]+)", origem)
    if not m:
        return origem if origem.startswith("gdrive:") else f"gdrive:{origem}"
    fid = m.group(1)
    try:
        r = subprocess.run(
            ["rclone", "lsjson", "--drive-root-folder-id", fid, "gdrive:", "--dirs-only"],
            capture_output=True, text=True, timeout=60, check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        _recusar_atomico(3, "balde-indisponivel", "acervo ingerir lote entrada", origem, f"falha ao consultar Drive: {e}")
    if r.returncode != 0:
        _recusar_atomico(1, "origem-inexistente", "acervo ingerir lote entrada", origem,
                         f"rclone não resolveu a pasta {fid}: {r.stderr.strip()}")
    return f"gdrive,root_folder_id={fid}:"


def _aterrissar_origem_atomico(origem: str) -> tuple[str, str]:
    remote = _resolver_gdrive_atomico(origem)
    slug = _slug_origem(origem)
    data = time.strftime("%Y%m%d")
    entrada = _criar_pasta_entrada_limpa(instancia() / "var" / "entrada", f"drive-{data}-{slug}")
    try:
        r = subprocess.run(
            ["rclone", "copy", remote, entrada, "--drive-acknowledge-abuse"],
            capture_output=True, text=True, timeout=1800, check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        _recusar_atomico(3, "balde-indisponivel", "acervo ingerir lote entrada", origem, f"rclone copy falhou: {e}")
    if r.returncode != 0:
        err_txt = r.stderr.strip()
        low_err = err_txt.lower()
        if "not found" in low_err or "doesn't exist" in low_err or "directory not found" in low_err:
            _recusar_atomico(1, "origem-inexistente", "acervo ingerir lote entrada", origem, err_txt)
        _recusar_atomico(1, "portao-entrada-reprovado", "acervo ingerir lote entrada", origem,
                         f"rclone copy falhou ({r.returncode}): {err_txt}")
    try:
        manifesto = obter_manifesto_rclone(remote)
        ok_p1, motivo_p1 = conferir_manifesto_portao_1(manifesto, entrada)
    except Exception as e:  # noqa: BLE001 — falha de conferência do Portão 1 barra a entrada antes do conversor
        _recusar_atomico(1, "portao-entrada-reprovado", "acervo ingerir lote entrada", origem, f"Portão 1 falhou: {e}")
    if not ok_p1:
        _recusar_atomico(1, "portao-entrada-reprovado", "acervo ingerir lote entrada", origem, motivo_p1)
    dig_m = hashlib.sha256("\n".join(manifesto).encode("utf-8")).hexdigest()
    return entrada, f"p1-{dig_m[:16]}"


def _enviar_objetos_balde(
    sessao: requests.Session,
    obras: list[dict],
    colecao: str,
    headers: dict[str, str],
) -> tuple[list[str], list[str]]:
    enviados: list[str] = []
    ja_no_balde: list[str] = []
    vistos: set[str] = set()
    q_col = urllib.parse.quote(colecao)

    for ob in obras:
        sha = ob["sha256"]
        if sha in vistos:
            continue
        vistos.add(sha)
        url = f"{BASE}/acervo/objetos/{sha}?colecao={q_col}"
        try:
            resp_head = sessao.head(url, headers=headers, timeout=30)
        except requests.exceptions.RequestException as e:
            _recusar_atomico(3, "balde-indisponivel", "acervo ingerir lote entrada", sha,
                             f"balde ou serviço do acervo indisponível: {e}")
        if resp_head.status_code == 200:
            ja_no_balde.append(sha)
            continue
        if resp_head.status_code in (401, 403):
            _recusar_atomico(4, "acesso-negado", "acervo ingerir lote entrada", sha,
                             f"acesso negado ao balde ({resp_head.status_code})")
        if resp_head.status_code >= 500:
            _recusar_atomico(3, "balde-indisponivel", "acervo ingerir lote entrada", sha,
                             f"balde indisponível ({resp_head.status_code}): {resp_head.text[:200]}")

        h_put = {
            **headers,
            "Content-Length": str(ob["tamanho"]),
            "Content-Type": _content_type_arquivo(ob["caminho"]),
        }
        try:
            with open(ob["caminho"], "rb") as f:
                resp_put = sessao.put(url, data=f, headers=h_put, timeout=300)
        except requests.exceptions.RequestException as e:
            _recusar_atomico(3, "balde-indisponivel", "acervo ingerir lote entrada", sha,
                             f"falha ao enviar objeto ao balde: {e}")
        if resp_put.status_code in (201, 204):
            enviados.append(sha)
        elif resp_put.status_code in (401, 403):
            _recusar_atomico(4, "acesso-negado", "acervo ingerir lote entrada", sha,
                             f"acesso negado ao gravar no balde ({resp_put.status_code})")
        elif resp_put.status_code >= 500:
            _recusar_atomico(3, "balde-indisponivel", "acervo ingerir lote entrada", sha,
                             f"balde indisponível ({resp_put.status_code}): {resp_put.text[:200]}")
        else:
            _recusar_atomico(1, "portao-entrada-reprovado", "acervo ingerir lote entrada", sha,
                             f"erro ao gravar objeto no balde ({resp_put.status_code}): {resp_put.text[:200]}")
    return enviados, ja_no_balde


def _cmd_lote_entrada(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="acervo ingerir lote entrada", add_help=False)
    p.add_argument("--origem", dest="origem", default=None)
    p.add_argument("--colecao", "--bucket", dest="colecao", default="firma")
    p.add_argument("--json", dest="como_json", action="store_true", default=False)
    p.add_argument("-h", "--help", "--ajuda", dest="ajuda", action="store_true", default=False)
    args, desconhecidos = p.parse_known_args(argv)

    if args.ajuda:
        sys.stderr.write("uso: acervo ingerir lote entrada [--origem <pasta|gdrive|url>] [--colecao <c>] [--json]\n")
        return 2
    if desconhecidos:
        _recusar_atomico(2, "parametro-invalido", "acervo ingerir lote entrada", " ".join(desconhecidos),
                         "informe apenas --origem, --colecao e --json")
    origem = _normalizar_origem(args.origem)
    colecao = _normalizar_colecao(args.colecao)
    if colecao not in _COLECOES_VALIDAS:
        _recusar_atomico(2, "parametro-invalido", "acervo ingerir lote entrada", colecao,
                         f"coleção inválida: esperado {' ou '.join(_COLECOES_VALIDAS)}")

    if _eh_origem_drive(origem):
        origem_local, manifesto_id = _aterrissar_origem_atomico(origem)
    else:
        if not (os.path.isdir(origem) or os.path.isfile(origem)):
            _recusar_atomico(1, "origem-inexistente", "acervo ingerir lote entrada", origem,
                             "informe um caminho local ou pasta do Drive existente")
        origem_local = os.path.abspath(origem)
        manifesto_id = ""

    obras, excecoes, _, sha256_pasta = _escanear_pasta_passe_unico(origem_local)
    if not manifesto_id:
        manifesto_id = f"local-{sha256_pasta[:16]}"
    if not obras:
        _recusar_atomico(1, "portao-entrada-reprovado", "acervo ingerir lote entrada", origem_local,
                         "nenhum arquivo legível encontrado na origem")
    if len(obras) > _TETO_RECOMENDADO_OBRAS:
        sys.stderr.write(
            f"ingerir: aviso: lote com {len(obras)} obras acima do teto recomendado de {_TETO_RECOMENDADO_OBRAS} "
            "por disparo único (TTL de 3600 s no Keycloak); retomada por --pedido continua suportada\n"
        )

    with requests.Session() as sessao:
        enviados, ja_no_balde = _enviar_objetos_balde(sessao, obras, colecao, _headers_api())

    saida = {
        "origem_local": origem_local,
        "sha256_pasta": sha256_pasta,
        "manifesto_id": manifesto_id,
        "colecao": colecao,
        "arquivos": [
            {"arquivo": o["rel"], "sha256": o["sha256"], "tamanho": o["tamanho"], "pasta_origem": o["pasta_origem"]}
            for o in obras
        ],
        "enviados": enviados,
        "ja_no_balde": ja_no_balde,
        "excecoes": [
            {"arquivo": e["rel"], "sha256": e["sha256"], "estado": e["estado"], "motivo": e["motivo"] or e["estado"]}
            for e in excecoes
        ],
    }
    if args.como_json:
        print(json.dumps(saida, ensure_ascii=False))
    else:
        print(
            f"entrada concluída: {len(obras)} arquivo(s) · enviados={len(enviados)} · "
            f"ja_no_balde={len(ja_no_balde)} · excecoes={len(excecoes)} · manifesto={manifesto_id}"
        )
    return 0


def _montar_itens_lote(obras: list[dict], sidecars: dict[str, dict], colecao: str) -> list[dict]:
    bucket = "pessoal" if colecao == "pessoal" else "acervo"
    itens: list[dict] = []
    for ob in obras:
        rel = ob["rel"]
        fp = ob["caminho"]
        sha = ob["sha256"]
        classif = dict(sidecars.get(rel) or sidecars.get(ob["nome"]) or {})
        titulo = classif.pop("titulo", None)
        if not titulo and fp.lower().endswith(".md"):
            titulo = extrair_titulo_de_md(fp)
        if not titulo:
            titulo = os.path.splitext(ob["nome"])[0]
        m_wiki = _RE_WIKI_DATADO.match(rel)
        if m_wiki:
            origem = {
                "tipo": "pagina",
                "endereco": f"wiki://{m_wiki.group(1)}",
                "objeto": f"{bucket}/{sha}",
                "edicao": m_wiki.group(2),
            }
        else:
            origem = {"tipo": "objeto", "objeto": f"{bucket}/{sha}"}
        item: dict = {"titulo": titulo, "arquivo": rel, "origem": origem}
        if classif:
            item["classificacao"] = classif
        itens.append(item)
    return itens


def _registrar_chegada_sessao(
    sessao: requests.Session,
    lote_id: str,
    obras: list[dict],
    excecoes: list[dict],
    sidecars: dict[str, dict],
    headers: dict[str, str],
) -> None:
    itens = itens_da_chegada(obras, excecoes, sidecars)
    if not itens:
        return
    try:
        r = sessao.post(f"{BASE}/acervo/chegada", json={"lote_id": lote_id, "itens": itens}, headers=headers, timeout=120)
        if r.status_code >= 400:
            sys.stderr.write(f"ingerir: aviso: a chegada não registrou ({r.status_code}): {r.text[:200]}\n")
    except (requests.exceptions.RequestException, ValueError) as e:
        sys.stderr.write(f"ingerir: aviso: a chegada não registrou ({type(e).__name__}); o lote segue\n")


def _aguardar_lote_sessao(sessao: requests.Session, lote_id: str, headers: dict[str, str]) -> dict:
    while True:
        try:
            r_chk = sessao.get(f"{BASE}/acervo/lotes/{lote_id}?espera=540", headers=headers, timeout=600)
        except requests.exceptions.RequestException as e:
            _recusar_atomico(3, "dependencia-indisponivel", "acervo ingerir lote incorporar", lote_id,
                             f"serviço do acervo sem resposta ao acompanhar lote: {e}")
        if r_chk.status_code >= 500:
            _recusar_atomico(3, "dependencia-indisponivel", "acervo ingerir lote incorporar", lote_id,
                             f"serviço do acervo retornou {r_chk.status_code}")
        if r_chk.status_code in (401, 403):
            _recusar_atomico(4, "acesso-negado", "acervo ingerir lote incorporar", lote_id,
                             f"acesso negado ao acompanhar lote ({r_chk.status_code})")
        if r_chk.status_code != 200:
            time.sleep(1.0)
            continue
        lote_atual = r_chk.json()
        if lote_atual.get("estado") in _ESTADOS_FIM_LOTE:
            return lote_atual
        time.sleep(1.0)


def _aplicar_ou_acompanhar_lote(
    sessao: requests.Session,
    lote: dict,
    sha256_pasta: str,
    headers: dict[str, str],
) -> tuple[dict, bool]:
    lote_id = lote["id"]
    estado = lote.get("estado")
    if estado == "concluido":
        return lote, True
    if estado == "em_execucao":
        return _aguardar_lote_sessao(sessao, lote_id, headers), False
    if estado != "planejado":
        return lote, bool(lote.get("ja_existente"))

    tem_aplicaveis = any(it.get("veredito") in ("criar", "edicao") for it in lote.get("itens") or [])
    if not tem_aplicaveis:
        return lote, True

    try:
        resp_app = sessao.post(
            f"{BASE}/acervo/lotes/{lote_id}/aplicar",
            json={"sha256_pasta": sha256_pasta},
            headers=headers,
            timeout=60,
        )
    except requests.exceptions.RequestException as e:
        _recusar_atomico(3, "dependencia-indisponivel", "acervo ingerir lote incorporar", lote_id,
                         f"serviço do acervo indisponível ao aplicar lote: {e}")
    if resp_app.status_code >= 500:
        _recusar_atomico(3, "dependencia-indisponivel", "acervo ingerir lote incorporar", lote_id,
                         f"serviço do acervo retornou {resp_app.status_code}")
    if resp_app.status_code in (401, 403):
        _recusar_atomico(4, "acesso-negado", "acervo ingerir lote incorporar", lote_id,
                         f"acesso negado ao aplicar lote ({resp_app.status_code})")
    if resp_app.status_code not in (200, 202, 409):
        _recusar_atomico(1, "portao-entrada-reprovado", "acervo ingerir lote incorporar", lote_id,
                         f"recusa ao aplicar lote ({resp_app.status_code}): {resp_app.text[:200]}")
    return _aguardar_lote_sessao(sessao, lote_id, headers), False


def _extrair_excecoes_incorporar(lote: dict, excecoes_triagem: list[dict]) -> list[dict]:
    excecoes = [
        {"arquivo": e["rel"], "veredito": e["estado"], "estado": e["estado"], "motivo": e["motivo"] or e["estado"]}
        for e in excecoes_triagem
    ]
    for it in lote.get("itens") or []:
        ver = it.get("veredito")
        est = it.get("estado")
        if ver not in _VEREDITOS_EXCECAO and est not in ("pulado", "parado", "falhou"):
            continue
        detalhes = [
            f"{p.get('portao')}:{p.get('title', p.get('resultado'))}" + (f" — {p['detail']}" if p.get("detail") else "")
            for p in it.get("portoes") or []
            if p.get("resultado") != "aprovado"
        ]
        if it.get("problem"):
            detalhes.append(it["problem"].get("detail") or it["problem"].get("title") or str(it["problem"]))
        excecoes.append({
            "arquivo": it.get("arquivo") or "-",
            "veredito": ver,
            "estado": est,
            "obra_id": it.get("obra_id"),
            "motivo": "; ".join(detalhes) if detalhes else (est or ver or "excecao"),
        })
    return excecoes


def _cmd_lote_incorporar(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="acervo ingerir lote incorporar", add_help=False)
    p.add_argument("--origem-local", dest="origem_local", default=None)
    p.add_argument("--sha256-pasta", dest="sha256_pasta", default=None)
    p.add_argument("--manifesto", dest="manifesto", default=None)
    p.add_argument("--colecao", "--bucket", dest="colecao", default="firma")
    p.add_argument("--pedido", dest="pedido", default=None)
    p.add_argument("--autor", dest="autor", default=None)
    p.add_argument("--json", dest="como_json", action="store_true", default=False)
    p.add_argument("-h", "--help", "--ajuda", dest="ajuda", action="store_true", default=False)
    args, desconhecidos = p.parse_known_args(argv)

    if args.ajuda:
        sys.stderr.write(
            "uso: acervo ingerir lote incorporar --origem-local <pasta> --sha256-pasta <sha> "
            "--manifesto <id> [--colecao <c>] [--pedido <id>] [--autor <slug>] [--json]\n"
        )
        return 2
    if desconhecidos:
        _recusar_atomico(2, "parametro-invalido", "acervo ingerir lote incorporar", " ".join(desconhecidos),
                         "informe apenas os parâmetros declarados para lote incorporar")
    origem_local = (args.origem_local or "").strip()
    sha256_pasta_arg = (args.sha256_pasta or "").strip()
    manifesto = (args.manifesto or "").strip()
    if not origem_local or not sha256_pasta_arg or not manifesto:
        _recusar_atomico(2, "parametro-invalido", "acervo ingerir lote incorporar", "(ausente)",
                         "informe --origem-local, --sha256-pasta e --manifesto")
    colecao = _normalizar_colecao(args.colecao)
    if colecao not in _COLECOES_VALIDAS:
        _recusar_atomico(2, "parametro-invalido", "acervo ingerir lote incorporar", colecao,
                         f"coleção inválida: esperado {' ou '.join(_COLECOES_VALIDAS)}")
    if not (os.path.isdir(origem_local) or os.path.isfile(origem_local)):
        _recusar_atomico(1, "origem-inexistente", "acervo ingerir lote incorporar", origem_local,
                         "pasta local de entrada não encontrada")

    obras, excecoes_triagem, sidecars, sha256_atual = _escanear_pasta_passe_unico(origem_local)
    if sha256_atual != sha256_pasta_arg:
        _recusar_atomico(1, "portao-entrada-reprovado", "acervo ingerir lote incorporar", sha256_atual,
                         f"sha256 da pasta mudou desde a entrada (esperado {sha256_pasta_arg})")

    itens = _montar_itens_lote(obras, sidecars, colecao)
    if not itens:
        saida_vazia = {
            "lote_id": "",
            "obras_criadas": [],
            "excecoes": _extrair_excecoes_incorporar({"itens": []}, excecoes_triagem),
            "ja_feito": True,
        }
        print(json.dumps(saida_vazia, ensure_ascii=False) if args.como_json else "incorporar: lote sem obras novas")
        return 0

    pedido_id = (args.pedido or "").strip() or (os.environ.get("PF_EXECUCAO_ID") or "").strip() or sha256_pasta_arg
    payload = {
        "autor": _resolver_autor(args.autor),
        "ate": "catalogar",
        "ocr": True,
        "semantico": False,
        "colecao": colecao,
        "itens": itens,
        "sha256_pasta": sha256_pasta_arg,
        "pedido_id": pedido_id,
    }
    headers = _headers_api()

    with requests.Session() as sessao:
        try:
            resp = sessao.post(f"{BASE}/acervo/lotes", json=payload, headers=headers, timeout=300)
        except requests.exceptions.RequestException as e:
            _recusar_atomico(3, "dependencia-indisponivel", "acervo ingerir lote incorporar", pedido_id,
                             f"serviço do acervo sem resposta: {e}")
        if resp.status_code >= 500:
            _recusar_atomico(3, "dependencia-indisponivel", "acervo ingerir lote incorporar", pedido_id,
                             f"serviço do acervo retornou {resp.status_code}")
        if resp.status_code in (401, 403):
            _recusar_atomico(4, "acesso-negado", "acervo ingerir lote incorporar", pedido_id,
                             f"acesso negado ao criar lote ({resp.status_code})")
        if resp.status_code != 201:
            _recusar_atomico(1, "portao-entrada-reprovado", "acervo ingerir lote incorporar", pedido_id,
                             f"erro ao planejar lote ({resp.status_code}): {resp.text[:200]}")
        lote = resp.json()
        if lote.get("estado") != "concluido":
            _registrar_chegada_sessao(sessao, lote["id"], obras, excecoes_triagem, sidecars, headers)
        lote_final, ja_feito = _aplicar_ou_acompanhar_lote(sessao, lote, sha256_pasta_arg, headers)

    obras_criadas = [
        it["obra_id"]
        for it in lote_final.get("itens") or []
        if it.get("obra_id") and it.get("veredito") in ("criar", "edicao") and it.get("estado") == "feito"
    ]
    excecoes = _extrair_excecoes_incorporar(lote_final, excecoes_triagem)
    saida = {
        "lote_id": lote_final["id"],
        "obras_criadas": obras_criadas,
        "excecoes": excecoes,
        "ja_feito": ja_feito,
    }
    if args.como_json:
        print(json.dumps(saida, ensure_ascii=False))
    else:
        print(
            f"incorporar concluído: lote={saida['lote_id']} · obras_criadas={len(obras_criadas)} · "
            f"excecoes={len(excecoes)} · ja_feito={ja_feito}"
        )
    return 0


_PRAZO_TRANSCRICAO_SEG = 4100.0
_ESPERA_POLL_TRANSCRICAO_SEG = 300


def _tratar_erro_http_lote(resp: requests.Response, onde: str, recebido: str, proximo: str) -> None:
    trecho = (resp.text or "")[:200].strip()
    detalhe = f": {trecho}" if trecho else ""
    if resp.status_code == 404:
        _recusar_atomico(1, "lote-inexistente", onde, recebido, f"lote não encontrado ({resp.status_code}){detalhe}", proximo=proximo)
    if resp.status_code in (401, 403):
        _recusar_atomico(4, "acesso-negado", onde, recebido, f"acesso negado ({resp.status_code}){detalhe}", proximo=proximo)
    if resp.status_code in (400, 422):
        _recusar_atomico(2, "parametro-invalido", onde, recebido, f"parâmetro recusado pelo serviço ({resp.status_code}){detalhe}", proximo=proximo)
    if resp.status_code >= 500:
        _recusar_atomico(3, "dependencia-indisponivel", onde, recebido, f"serviço do acervo indisponível ({resp.status_code}){detalhe}", proximo=proximo)
    _recusar_atomico(1, "erro-lote", onde, recebido, f"serviço retornou {resp.status_code}{detalhe}", proximo=proximo)


def _decodificar_json_lote(resp: requests.Response, onde: str, recebido: str, proximo: str) -> dict:
    try:
        dados = resp.json()
    except ValueError as e:
        _recusar_atomico(3, "dependencia-indisponivel", onde, recebido, f"resposta inválida do serviço do acervo: {e}", proximo=proximo)
    if not isinstance(dados, dict):
        _recusar_atomico(3, "dependencia-indisponivel", onde, recebido, "resposta do serviço do acervo não é um objeto JSON", proximo=proximo)
    return dados


def _parse_args_lote_atomico(
    argv: list[str],
    *,
    onde: str,
    uso: str,
    proximo: str,
    flag_extra: tuple[str, str] | None = None,
) -> tuple[argparse.Namespace | None, str]:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("lote_id", nargs="?", default=None)
    if flag_extra is not None:
        parser.add_argument(flag_extra[0], dest=flag_extra[1], action="store_true", default=False)
    parser.add_argument("--json", dest="como_json", action="store_true", default=False)
    parser.add_argument("-h", "--help", "--ajuda", dest="ajuda", action="store_true", default=False)
    args, desconhecidos = parser.parse_known_args(argv)
    if args.ajuda:
        sys.stderr.write(f"uso: {uso}\n")
        return None, ""
    if desconhecidos:
        _recusar_atomico(
            2, "parametro-invalido", onde, " ".join(desconhecidos),
            f"argumento ou opção desconhecida: {' '.join(desconhecidos)}", proximo=proximo,
        )
    if args.lote_id is None:
        _recusar_atomico(2, "parametro-invalido", onde, "", f"informe o identificador do lote ({uso})", proximo=proximo)
    return args, args.lote_id.strip()


def _post_acao_lote(lote_id: str, rota: str, payload: dict, *, onde: str, proximo: str, timeout: int = 300) -> dict:
    url = f"{BASE}/acervo/lotes/{urllib.parse.quote(lote_id, safe='')}/{rota}"
    with requests.Session() as sessao:
        try:
            resp = sessao.post(url, json=payload, headers=_headers_api(), timeout=timeout)
        except requests.exceptions.RequestException as e:
            _recusar_atomico(3, "dependencia-indisponivel", onde, lote_id, f"serviço do acervo sem resposta: {e}", proximo=proximo)
        if resp.status_code != 200:
            _tratar_erro_http_lote(resp, onde, lote_id, proximo)
        return _decodificar_json_lote(resp, onde, lote_id, proximo)


def _cmd_lote_transcrever(argv: list[str]) -> int:
    onde = "acervo espelhar lote"
    proximo = "acervo espelhar --help"
    args, lote_id = _parse_args_lote_atomico(
        argv, onde=onde, uso="acervo espelhar lote <lote_id> [--paralelo-replicas] [--json]",
        proximo=proximo, flag_extra=("--paralelo-replicas", "paralelo_replicas"),
    )
    if args is None:
        return 2
    if not lote_id:
        saida_vazia = {
            "lote_id": "",
            "estado": "concluido",
            "transcritas": [],
            "excecoes_transcricao": [],
            "diagnostico_seccionamento": [],
        }
        print(json.dumps(saida_vazia, ensure_ascii=False) if args.como_json else "transcrever: lote vazio (nada a transcrever)")
        return 0
    url = f"{BASE}/acervo/lotes/{urllib.parse.quote(lote_id, safe='')}/transcrever"
    headers = _headers_api()
    inicio = time.monotonic()
    with requests.Session() as sessao:
        try:
            resp = sessao.post(url, json={"paralelo_replicas": bool(args.paralelo_replicas)}, headers=headers, timeout=120)
        except requests.exceptions.RequestException as e:
            _recusar_atomico(3, "dependencia-indisponivel", onde, lote_id, f"serviço do acervo sem resposta: {e}", proximo=proximo)
        if resp.status_code not in (200, 202):
            _tratar_erro_http_lote(resp, onde, lote_id, proximo)
        dados = _decodificar_json_lote(resp, onde, lote_id, proximo)
        while dados.get("estado") == "em_andamento":
            restante = _PRAZO_TRANSCRICAO_SEG - (time.monotonic() - inicio)
            if restante <= 0:
                _recusar_atomico(5, "prazo-esgotado", onde, lote_id, f"transcrição excedeu o prazo de {int(_PRAZO_TRANSCRICAO_SEG)} s", proximo=proximo)
            espera = min(_ESPERA_POLL_TRANSCRICAO_SEG, max(1, int(restante)))
            try:
                r_poll = sessao.get(f"{url}?espera={espera}", headers=headers, timeout=espera + 60)
            except requests.exceptions.Timeout:
                if time.monotonic() - inicio >= _PRAZO_TRANSCRICAO_SEG:
                    _recusar_atomico(5, "prazo-esgotado", onde, lote_id, f"transcrição excedeu o prazo de {int(_PRAZO_TRANSCRICAO_SEG)} s", proximo=proximo)
                _recusar_atomico(3, "dependencia-indisponivel", onde, lote_id, "tempo esgotado aguardando resposta do serviço do acervo", proximo=proximo)
            except requests.exceptions.RequestException as e:
                _recusar_atomico(3, "dependencia-indisponivel", onde, lote_id, f"serviço do acervo sem resposta ao acompanhar transcrição: {e}", proximo=proximo)
            if r_poll.status_code != 200:
                _tratar_erro_http_lote(r_poll, onde, lote_id, proximo)
            dados = _decodificar_json_lote(r_poll, onde, lote_id, proximo)
            if dados.get("estado") == "em_andamento":
                time.sleep(1.0)
    saida = {
        "lote_id": dados.get("lote_id") or lote_id,
        "estado": dados.get("estado") or "concluido",
        "transcritas": dados.get("transcritas") or [],
        "excecoes_transcricao": dados.get("excecoes_transcricao") or [],
        "diagnostico_seccionamento": dados.get("diagnostico_seccionamento") or [],
    }
    if args.como_json:
        print(json.dumps(saida, ensure_ascii=False))
    else:
        print(f"transcrever concluído: lote={saida['lote_id']} · transcritas={len(saida['transcritas'])} · excecoes={len(saida['excecoes_transcricao'])}")
    return 0


def _cmd_lote_catalogar_maquina(argv: list[str]) -> int:
    onde = "acervo catalogar lote"
    proximo = "acervo catalogar --help"
    args, lote_id = _parse_args_lote_atomico(
        argv, onde=onde, uso="acervo catalogar lote <lote_id> [--maquina] [--json]",
        proximo=proximo, flag_extra=("--maquina", "maquina"),
    )
    if args is None:
        return 2
    if not lote_id:
        saida_vazia = {"lote_id": "", "job_id": None, "catalogadas": [], "lacunas_catalogacao": [], "obras_sem_especie": []}
        print(json.dumps(saida_vazia, ensure_ascii=False) if args.como_json else "catalogar-maquina: lote vazio")
        return 0
    dados = _post_acao_lote(lote_id, "catalogar-maquina", {}, onde=onde, proximo=proximo)
    saida = {
        "lote_id": dados.get("lote_id") or lote_id,
        "job_id": dados.get("job_id"),
        "catalogadas": dados.get("catalogadas") or [],
        "lacunas_catalogacao": dados.get("lacunas_catalogacao") or [],
        "obras_sem_especie": dados.get("obras_sem_especie") or [],
    }
    if args.como_json:
        print(json.dumps(saida, ensure_ascii=False))
    else:
        suf_job = f" · job={saida['job_id']}" if saida.get("job_id") else ""
        print(f"catalogar-maquina concluído: lote={saida['lote_id']}{suf_job} · lacunas={len(saida['lacunas_catalogacao'])} · sem_especie={len(saida['obras_sem_especie'])}")
    return 0


def _cmd_lote_conferir_duplicatas(argv: list[str]) -> int:
    onde = "acervo verificar lote"
    proximo = "acervo verificar --help"
    args, lote_id = _parse_args_lote_atomico(
        argv, onde=onde, uso="acervo verificar lote <lote_id> [--duplicatas] [--json]",
        proximo=proximo, flag_extra=("--duplicatas", "duplicatas"),
    )
    if args is None:
        return 2
    if not lote_id:
        saida_vazia = {"lote_id": "", "duplicatas_estacionadas": []}
        print(json.dumps(saida_vazia, ensure_ascii=False) if args.como_json else "duplicatas: lote vazio")
        return 0
    dados = _post_acao_lote(lote_id, "duplicatas", {}, onde=onde, proximo=proximo)
    saida = {
        "lote_id": dados.get("lote_id") or lote_id,
        "duplicatas_estacionadas": dados.get("duplicatas_estacionadas") or [],
    }
    if args.como_json:
        print(json.dumps(saida, ensure_ascii=False))
    else:
        print(f"duplicatas concluído: lote={saida['lote_id']} · estacionadas={len(saida['duplicatas_estacionadas'])}")
    return 0


def _cmd_lote_fechar(argv: list[str]) -> int:
    onde = "acervo promover lote"
    proximo = "acervo promover --help"
    args, lote_id = _parse_args_lote_atomico(
        argv, onde=onde, uso="acervo promover lote <lote_id> [--fechar] [--json]",
        proximo=proximo, flag_extra=("--fechar", "fechar"),
    )
    if args is None:
        return 2
    if not lote_id:
        saida_vazia = {
            "lote_id": "",
            "resumo_lote": {
                "lote_id": "",
                "promovidas": [],
                "retidas": [],
                "excecoes": [],
                "lacunas_catalogacao": [],
                "duplicatas_estacionadas": [],
                "obras_sem_especie": [],
                "diagnostico_seccionamento": [],
                "totais": {
                    "promovidas": 0,
                    "retidas": 0,
                    "excecoes": 0,
                    "lacunas_catalogacao": 0,
                    "duplicatas_estacionadas": 0,
                    "obras_sem_especie": 0,
                },
            },
        }
        print(json.dumps(saida_vazia, ensure_ascii=False) if args.como_json else "fechar: lote vazio")
        return 0
    dados = _post_acao_lote(lote_id, "fechar", {}, onde=onde, proximo=proximo)
    resumo = dados.get("resumo_lote") if isinstance(dados.get("resumo_lote"), dict) else {}
    saida = {"lote_id": dados.get("lote_id") or lote_id, "resumo_lote": resumo}
    if args.como_json:
        print(json.dumps(saida, ensure_ascii=False))
    else:
        tot = resumo.get("totais") if isinstance(resumo.get("totais"), dict) else {}
        print(f"fechar concluído: lote={saida['lote_id']} · promovidas={tot.get('promovidas', 0)} · retidas={tot.get('retidas', 0)}")
    return 0


def _cmd_lote(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "--ajuda"):
        sys.stderr.write("uso: acervo ingerir lote <entrada|incorporar> [opções]\n")
        return 2
    sub = argv[0]
    if sub == "entrada":
        return _cmd_lote_entrada(argv[1:])
    if sub == "incorporar":
        return _cmd_lote_incorporar(argv[1:])
    if sub == "transcrever":
        return _cmd_lote_transcrever(argv[1:])
    if sub == "catalogar-maquina":
        return _cmd_lote_catalogar_maquina(argv[1:])
    if sub == "conferir-duplicatas":
        return _cmd_lote_conferir_duplicatas(argv[1:])
    if sub == "fechar":
        return _cmd_lote_fechar(argv[1:])
    _recusar_atomico(2, "parametro-invalido", "acervo ingerir lote", sub,
                     "subcomando inválido; use 'entrada', 'incorporar', 'transcrever', 'catalogar-maquina', 'conferir-duplicatas' ou 'fechar'")
    return 2


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "lote":
        sys.exit(_cmd_lote(sys.argv[2:]))
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--lote", dest="lote", default=None)
    parser.add_argument("--origem", dest="origem", default=None)
    parser.add_argument("--drive", dest="drive", nargs="?", const="PlataFirma/entrada", default=None)
    parser.add_argument("--motor", dest="motor", default=None)
    parser.add_argument("--apply", dest="apply", action="store_true", default=False)
    parser.add_argument("--ate", dest="ate", default="catalogar")
    parser.add_argument("--ocr", dest="ocr", action="store_true", default=False)
    parser.add_argument("--semantico", dest="semantico", action="store_true", default=False)
    parser.add_argument("--autor", dest="autor", default=None)
    parser.add_argument("--colecao", "--bucket", dest="colecao", default="firma")
    parser.add_argument("--json", dest="como_json", action="store_true", default=False)
    parser.add_argument("--tabela", dest="mostrar_tabela", action="store_true", default=False)
    parser.add_argument("-h", "--help", "--ajuda", dest="ajuda", action="store_true", default=False)

    args, desconhecidos = parser.parse_known_args()

    if args.ajuda:
        sys.stdout.write(USO + "\n")
        sys.exit(0)

    if desconhecidos:
        flags = [d for d in desconhecidos if d.startswith("-")]
        if flags:
            _recusar_atomico(2, "flag-desconhecida", "acervo ingerir", flags[0], "", fatos={"flag": flags[0]})
        _recusar_atomico(
            2, "argumento-excedente", "acervo ingerir", " ".join(desconhecidos), "",
            fatos={"excedente": " ".join(desconhecidos)},
        )

    fontes = [k for k, v in [("--lote", args.lote), ("--origem", args.origem), ("--drive", args.drive)] if v is not None]
    if len(fontes) > 1:
        _recusar_atomico(2, "combinacao-invalida", "acervo ingerir", " ".join(fontes), "", fatos={"opcoes": fontes})

    if not fontes:
        _recusar_atomico(
            2, "argumento-ausente", "acervo ingerir", "(ausente)", "",
            fatos={"argumento": "<pasta>", "formato": "--lote <pasta> | --origem <gdrive:pasta|url> | --drive [<pasta>]"},
        )

    if args.drive is not None:
        args.lote = aterrissar_drive(args.drive)
    elif args.origem:
        args.lote = aterrissar_origem(args.origem)

    if not (os.path.isdir(args.lote) or os.path.isfile(args.lote)):
        _recusar_atomico(1, "origem-inexistente", "acervo ingerir", args.lote, "", fatos={"origem": args.lote})

    if args.ate not in ("catalogar", "chunk", "embed", "vetor"):
        _recusar_atomico(
            2, "valor-fora-da-lista", "acervo ingerir", args.ate, "",
            fatos={"campo": "--ate", "valor": args.ate, "validos": ["catalogar", "chunk", "embed", "vetor"]},
        )

    if args.ate != "catalogar":
        alvo = "Transcrever" if args.ate == "chunk" else "Transcrever, Indexar e pôr no ar"
        sys.stderr.write(
            f"ingerir: --ate {args.ate}: o lote cataloga e, no --apply, encadeia obra a obra até {alvo} "
            f"(acervo espelhar; motor {args.motor or 'rag'} indexar; acervo promover). A obra que um portão barra "
            "para ali, com o portão dito; as outras seguem.\n"
        )
    elif args.motor or args.ocr:
        sys.stderr.write("ingerir: aviso: --motor e --ocr só valem com --ate além de catalogar; ignorados\n")
        args.motor, args.ocr = None, False

    autor = args.autor
    if not autor:
        cad = os.environ.get("PF_CADEIRA", "").strip().lower()
        if cad:
            cad = cad.removeprefix("claudinho-").removeprefix("claudinha-")
            autor = cad
        else:
            autor = "dados"

    headers = {}
    if TOKEN:
        headers["authorization"] = f"Bearer {TOKEN}"

    arquivos, sidecars = escanear_pasta(args.lote)
    if not arquivos:
        sys.stderr.write(f"ingerir: erro: nenhum arquivo de conteúdo encontrado em {args.lote}\n")
        sys.exit(1)

    itens = []
    for rel, fp in arquivos:
        with open(fp, "rb") as f:
            corpo = f.read()
        sha256 = hashlib.sha256(corpo).hexdigest()

        if len(corpo) > 0:
            subir_objeto(fp, sha256, args.colecao, headers)

        classif = sidecars.get(rel) or sidecars.get(os.path.basename(rel)) or {}
        classif = dict(classif)
        titulo = classif.pop("titulo", None)
        if not titulo and fp.lower().endswith(".md"):
            titulo = extrair_titulo_de_md(fp)
        if not titulo:
            titulo = os.path.splitext(os.path.basename(rel))[0]

        m_wiki = _RE_WIKI_DATADO.match(rel)
        if m_wiki:
            pagina = m_wiki.group(1)
            edicao = m_wiki.group(2)
            origem = {
                "tipo": "pagina",
                "endereco": f"wiki://{pagina}",
                "objeto": f"acervo/{sha256}",
                "edicao": edicao,
            }
        else:
            origem = {
                "tipo": "objeto",
                "objeto": f"acervo/{sha256}",
            }

        item = {
            "titulo": titulo,
            "arquivo": rel,
            "origem": origem,
        }
        if classif:
            item["classificacao"] = classif
        itens.append(item)

    # O lote do servidor só incorpora: transcrever e indexar são atos próprios,
    # encadeados aqui depois do aplicar (encadear_estagios).
    sha256_pasta = calcular_sha256_pasta(args.lote)
    payload = {
        "autor": autor,
        "ate": "catalogar",
        "ocr": False,
        "semantico": args.semantico,
        "colecao": args.colecao,
        "itens": itens,
        "sha256_pasta": sha256_pasta,
    }

    # O conversor é sob demanda (#4026): o lote o liga antes, com ou sem --apply, porque o plano e o
    # aplicar leem a ficha de cada arquivo nele; com o conversor fora, o plano esperava até o prazo da
    # porta (#4106). O timer conversor-ocioso o desliga depois; falhar aqui não barra o lote.
    subprocess.run(["bash", os.path.join(HARNESS_DIR, "bin", "_infra", "conversor-sob-demanda"), "acordar"],
                   check=False)

    try:
        resp = requests.post(f"{BASE}/acervo/lotes", json=payload, headers=headers)
    except requests.exceptions.RequestException as e:
        falha_indeterminavel(e)

    if resp.status_code >= 500:
        falha_indeterminavel(resp)
    if resp.status_code != 201:
        try:
            pj = resp.json()
            sys.stderr.write(f"ingerir: erro {resp.status_code} ({pj.get('title', 'Erro')}): {pj.get('detail', resp.text)}\n")
        except Exception:
            sys.stderr.write(f"ingerir: erro {resp.status_code}: {resp.text}\n")
        sys.exit(1)

    lote = resp.json()

    lote_id = lote["id"]

    # [3096] Gravar manifesto do lote na bancada
    def salvar_manifesto(lote_obj):
        bancada_conf = os.path.expanduser("~/.config/platafirma/bancada")
        if os.path.exists(bancada_conf):
            bancada = open(bancada_conf).read().strip()
            lotes_dir = os.path.join(bancada, "registro", "lotes")
            os.makedirs(lotes_dir, exist_ok=True)
            manifesto = os.path.join(lotes_dir, f"{lote_obj['id']}.json")
            with open(manifesto, "w", encoding="utf-8") as f:
                json.dump(lote_obj, f, indent=2, ensure_ascii=False)
    
    salvar_manifesto(lote)

    # a chegada (itens 3 a 5): registra o que chegou e o que ficou de fora; o plano só lista
    linhas_excecoes = registrar_chegada_da_carga(args.lote, lote_id, sidecars, headers, registrar=args.apply)

    if not args.apply:
        if args.como_json:
            print(json.dumps(lote, indent=2, ensure_ascii=False))
        elif args.mostrar_tabela:
            print(formatar_tabela_plano(lote))
        else:
            print(formatar_resumo_veredito_e_excecoes(lote, fase="plano"))
        mostrar_excecoes_da_carga(linhas_excecoes, args.como_json)
        reprovados = sum(1 for it in lote.get("itens", []) if it.get("veredito") == "reprovado")
        if reprovados > 0:
            sys.exit(3)
        excecoes_cnt = sum(
            1 for it in lote.get("itens", [])
            if it.get("veredito") in ("bloqueada", "ja_ingerido", "auxiliar", "sem_leitor", "vazio", "json_comum")
        )
        if excecoes_cnt > 0:
            sys.exit(2)
        sys.exit(0)

    # Execução assíncrona (--apply)
    try:
        resp_app = requests.post(f"{BASE}/acervo/lotes/{lote_id}/aplicar", json={"sha256_pasta": sha256_pasta}, headers=headers)
    except requests.exceptions.RequestException as e:
        falha_indeterminavel(e)

    if resp_app.status_code >= 500:
        falha_indeterminavel(resp_app)
    if resp_app.status_code not in (200, 202):
        sys.stderr.write(f"ingerir: erro ao aplicar lote ({resp_app.status_code}): {resp_app.text}\n")
        sys.exit(1)

    while True:
        try:
            r_chk = requests.get(f"{BASE}/acervo/lotes/{lote_id}?espera=540", headers=headers, timeout=600)
        except requests.exceptions.RequestException as e:
            falha_indeterminavel(e)
        if r_chk.status_code >= 500:
            falha_indeterminavel(r_chk)
        if r_chk.status_code != 200:
            time.sleep(1.0)
            continue
        lote_atual = r_chk.json()
        if lote_atual.get("estado") in ("concluido", "falhou", "cancelado"):
            lote = lote_atual
            break
        time.sleep(1.0)

    if args.como_json:
        print(json.dumps(lote, indent=2, ensure_ascii=False))
    elif args.mostrar_tabela:
        print(formatar_tabela_aplicado(lote))
    else:
        print(formatar_resumo_veredito_e_excecoes(lote, fase="aplicado"))

    mostrar_excecoes_da_carga(linhas_excecoes, args.como_json)
    salvar_manifesto(lote)
    if lote.get("estado") != "concluido":
        sys.exit(1)
    reprovados = sum(1 for it in lote.get("itens", []) if it.get("veredito") == "reprovado" or it.get("estado") == "falhou")
    if reprovados == 0 and limpar_staging_entrada(args.lote):
        sys.stderr.write(f"ingerir: staging local limpo: {args.lote}\n")
    if args.ate == "catalogar":
        if reprovados > 0:
            sys.exit(3)
        excecoes_cnt = sum(
            1 for it in lote.get("itens", [])
            if it.get("veredito") in ("bloqueada", "ja_ingerido", "auxiliar", "sem_leitor", "vazio", "json_comum")
            or it.get("estado") in ("pulado", "parado")
        )
        if excecoes_cnt > 0:
            sys.exit(2)
        sys.exit(0)
    barradas = encadear_estagios(lote, args.ate, args.motor or "rag", autor)
    sys.exit(1 if barradas else 0)


if __name__ == "__main__":
    main()
