# componente: componente:verbo-acervo
"""Operações de lote do verbo `acervo` pela `api:acervo`: criar, decidir item e encerrar."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from acervo.cliente import ClienteAcervo
from cliente_io.recusa import Recusa
from escrita_doc import ler_documento
from leitura_atos import analisar_opcoes, recusa_forma
from leitura_formatacao import formatar_lote_texto

_BLOCO_HASH = 256 * 1024
_TIMEOUT_RCLONE_S = 1800
_TIMEOUT_RCLONE_LS_S = 60
_RE_GDRIVE_FOLDER = re.compile(r"/folders/([A-Za-z0-9_-]+)")
_RE_ITEM_LOTE = re.compile(r"^lote:([^.\s]+)\.(\d+)$")
_ARQUIVOS_FANTASMA = frozenset({"thumbs.db", "desktop.ini", ".ds_store"})
_PASTAS_IGNORADAS = frozenset({"__macosx", ".git"})
_TIPOS_LOTE = ("entrada", "reextracao")
_ESTADOS_ATIVOS = frozenset({"pendente", "em_execucao", "aguardando_decisao"})


@dataclass(frozen=True)
class ResultadoLote:
    """Saída pronta de uma escrita de lote."""

    texto: str
    json_payload: dict[str, Any] | None = None


def _eh_fantasma(caminho: Path, raiz: Path) -> bool:
    rel = caminho.relative_to(raiz) if caminho != raiz else Path(caminho.name)
    for parte in rel.parts[:-1]:
        if parte.startswith(".") or parte.lower() in _PASTAS_IGNORADAS:
            return True
    nome = caminho.name
    return nome.startswith(".") or nome.lower() in _ARQUIVOS_FANTASMA


def _sha256_arquivo(caminho: Path) -> str:
    h = hashlib.sha256()
    with caminho.open("rb") as fh:
        while bloco := fh.read(_BLOCO_HASH):
            h.update(bloco)
    return h.hexdigest()


def _resolver_remoto_gdrive(origem: str) -> str:
    m = _RE_GDRIVE_FOLDER.search(origem)
    if not m:
        return origem if origem.startswith("gdrive:") else f"gdrive:{origem}"
    fid = m.group(1)
    try:
        r = subprocess.run(
            ["rclone", "lsjson", "--drive-root-folder-id", fid, "gdrive:", "--dirs-only"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_RCLONE_LS_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise Recusa(
            saida=3,
            codigo="dependencia-indisponivel",
            onde="acervo criar lote",
            recebido=origem,
            regra="verbo:acervo#criar",
            cura=f"Falha ao acionar rclone para a pasta {fid}: {exc}",
            proximo="acervo criar --help",
        ) from exc
    if r.returncode != 0:
        raise Recusa(
            saida=1,
            codigo="origem-invalida",
            onde="acervo criar lote",
            recebido=origem,
            regra="verbo:acervo#criar",
            cura=f"rclone não resolveu a pasta {fid}: {r.stderr.strip()[:200]}",
            proximo="acervo criar --help",
        )
    return f"gdrive,root_folder_id={fid}:"


def _baixar_gdrive(origem: str) -> Path:
    remoto = _resolver_remoto_gdrive(origem)
    staging = Path(tempfile.mkdtemp(prefix="acervo-lote-"))
    try:
        r = subprocess.run(
            ["rclone", "copy", remoto, str(staging), "--drive-acknowledge-abuse"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_RCLONE_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        shutil.rmtree(staging, ignore_errors=True)
        raise Recusa(
            saida=3,
            codigo="dependencia-indisponivel",
            onde="acervo criar lote",
            recebido=origem,
            regra="verbo:acervo#criar",
            cura=f"rclone copy falhou: {exc}",
            proximo="acervo criar --help",
        ) from exc
    if r.returncode != 0:
        shutil.rmtree(staging, ignore_errors=True)
        raise Recusa(
            saida=1,
            codigo="origem-invalida",
            onde="acervo criar lote",
            recebido=origem,
            regra="verbo:acervo#criar",
            cura=f"rclone copy saiu {r.returncode}: {r.stderr.strip()[:200]}",
            proximo="acervo criar --help",
        )
    return staging


def _coletar_arquivos_locais(origem: Path) -> list[tuple[Path, str]]:
    if not origem.exists():
        raise Recusa(
            saida=1,
            codigo="origem-inexistente",
            onde="acervo criar lote",
            recebido=str(origem),
            regra="verbo:acervo#criar",
            cura=f"O caminho «{origem}» não existe.",
            proximo="acervo criar --help",
        )
    if origem.is_file():
        if origem.stat().st_size == 0:
            return []
        return [(origem, origem.name)]

    achados: list[tuple[Path, str]] = []
    for caminho in sorted(origem.rglob("*")):
        if not caminho.is_file() or caminho.is_symlink():
            continue
        if _eh_fantasma(caminho, origem):
            continue
        if caminho.stat().st_size == 0:
            continue
        achados.append((caminho, caminho.relative_to(origem).as_posix()))
    return achados


def _coletar_obras_reextracao(pos: Sequence[str], vals: Mapping[str, str], stdin_txt: str) -> list[str]:
    obras: list[str] = [p.strip().removeprefix("obra:") for p in pos if p.strip()]
    if vals.get("--obra"):
        obras.extend(p.strip().removeprefix("obra:") for p in vals["--obra"].split(",") if p.strip())
    if not obras and stdin_txt.strip():
        dados, _ = ler_documento(stdin_txt, ato="criar")
        brutas = dados.get("obras")
        if isinstance(brutas, list):
            obras.extend(str(o).strip().removeprefix("obra:") for o in brutas if str(o).strip())
        elif isinstance(dados.get("obra"), str) and dados["obra"].strip():
            obras.append(dados["obra"].strip().removeprefix("obra:"))
    dedup = list(dict.fromkeys(obras))
    if not dedup:
        raise recusa_forma(
            "criar",
            "argumento-ausente",
            "lote --tipo reextracao",
            "Informe ao menos um código de obra (posicional, --obra ou YAML `obras:` na entrada padrão).",
        )
    return dedup


def _criar_lote_entrada(
    cli: ClienteAcervo,
    origem_txt: str,
    metodo: str,
    *,
    pedido: str | None,
    em_json: bool,
) -> ResultadoLote:
    eh_gdrive = origem_txt.startswith("gdrive:") or bool(_RE_GDRIVE_FOLDER.search(origem_txt))
    staging = _baixar_gdrive(origem_txt) if eh_gdrive else None
    raiz = staging if staging is not None else Path(origem_txt).expanduser()
    try:
        arquivos = _coletar_arquivos_locais(raiz)
        if not arquivos:
            raise Recusa(
                saida=1,
                codigo="pasta-vazia",
                onde="acervo criar lote",
                recebido=origem_txt,
                regra="verbo:acervo#criar",
                cura="Nenhum arquivo elegível encontrado na origem informada.",
                proximo="acervo criar --help",
            )
        itens: list[dict[str, str]] = []
        enviados = 0
        ja_na_guarda = 0
        for caminho, nome_rel in arquivos:
            sha = _sha256_arquivo(caminho)
            if cli.enviar_arquivo(sha, caminho, nome=nome_rel):
                enviados += 1
            else:
                ja_na_guarda += 1
            itens.append({"sha256": sha, "nome": nome_rel})
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)

    dado = cli.criar_lote({"tipo": "entrada", "metodo": metodo, "itens": itens}, idempotency_key=pedido).dados
    return _formatar_criacao(dado, enviados=enviados, ja_na_guarda=ja_na_guarda, em_json=em_json)


def _formatar_criacao(
    dado: Mapping[str, Any],
    *,
    enviados: int,
    ja_na_guarda: int,
    em_json: bool,
) -> ResultadoLote:
    numero = int(dado.get("numero") or 0)
    lote_ref = str(dado.get("lote") or f"lote:{numero}")
    if em_json:
        payload: dict[str, Any] = {
            "ok": True,
            "numero": numero,
            "lote": lote_ref,
            "tipo": dado.get("tipo"),
            "estado": dado.get("estado"),
            "enviados": enviados,
            "ja_na_guarda": ja_na_guarda,
            "total_itens": int(dado.get("total_itens") or 0),
            "dado": dado,
        }
        return ResultadoLote("", json_payload=payload)
    cab = f"{lote_ref} aberto · {dado.get('tipo')} · originais novos={enviados}, já na guarda={ja_na_guarda}\n"
    return ResultadoLote(cab + formatar_lote_texto(dado))


def _normalizar_metodo_vazio(args: Sequence[str]) -> list[str]:
    limpos: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--metodo" and i + 1 < len(args) and not args[i + 1].strip():
            i += 2
            continue
        if tok.startswith("--metodo=") and not tok.partition("=")[2].strip():
            i += 1
            continue
        limpos.append(tok)
        i += 1
    return limpos


def executar_criar_lote(cli: ClienteAcervo, resto: Sequence[str], stdin_txt: str) -> ResultadoLote:
    """Executa `acervo criar lote` para entrada de pasta/arquivo/gdrive ou reextração de obras."""
    pos, vals, bools = analisar_opcoes(
        "criar",
        _normalizar_metodo_vazio(resto),
        com_valor=frozenset({"--origem", "--tipo", "--metodo", "--obra", "--pedido"}),
        sem_valor=frozenset({"--json"}),
    )
    em_json = "--json" in bools
    tipo = (vals.get("--tipo") or "entrada").strip()
    if tipo not in _TIPOS_LOTE:
        raise recusa_forma("criar", "valor-fora-da-lista", tipo, f"--tipo aceita apenas: {', '.join(_TIPOS_LOTE)}.")
    metodo = (vals.get("--metodo") or "perfil").strip()
    pedido = vals.get("--pedido")

    if tipo == "reextracao":
        obras = _coletar_obras_reextracao(pos, vals, stdin_txt)
        dado = cli.criar_lote(
            {"tipo": "reextracao", "metodo": metodo, "itens": [{"obra": o} for o in obras]},
            idempotency_key=pedido,
        ).dados
        return _formatar_criacao(dado, enviados=0, ja_na_guarda=len(obras), em_json=em_json)

    origem_txt = vals.get("--origem") or (pos[0] if pos else "")
    if vals.get("--origem") and pos:
        raise recusa_forma("criar", "combinacao-invalida", " ".join(pos), "Informe a origem posicional ou em --origem, não nos dois.")
    if len(pos) > 1:
        raise recusa_forma("criar", "argumento-extra", " ".join(pos[1:]), "acervo criar lote aceita apenas uma pasta ou arquivo de origem.")
    if not origem_txt.strip():
        raise recusa_forma("criar", "argumento-ausente", "lote", "Informe a pasta, o arquivo ou o caminho gdrive: em `acervo criar lote <origem>`.")
    return _criar_lote_entrada(cli, origem_txt.strip(), metodo, pedido=pedido, em_json=em_json)


def eh_alvo_item_lote(alvo: str) -> bool:
    """Indica se o endereço segue o formato `lote:<n>.<posicao>`."""
    return bool(_RE_ITEM_LOTE.match(alvo.strip()))


def executar_trocar_lote_item(
    cli: ClienteAcervo,
    alvo: str,
    vals: Mapping[str, str],
    stdin_txt: str,
    *,
    em_json: bool,
) -> ResultadoLote:
    """Executa `acervo trocar lote:<n>.<posicao>` lendo `Decisao` YAML da entrada padrão."""
    m = _RE_ITEM_LOTE.match(alvo.strip())
    if not m:
        raise recusa_forma("trocar", "forma-invalida", alvo, "Use o formato lote:<n>.<posicao>.")
    lote_ref, pos_str = m.group(1), m.group(2)
    posicao = int(pos_str)
    dados, _ = ler_documento(stdin_txt, ato="trocar")
    resp = cli.decidir_item_lote(lote_ref, posicao, dados, idempotency_key=vals.get("--pedido")).dados
    if em_json:
        return ResultadoLote("", json_payload={"ok": True, "endereco": alvo, "acao": "decidido", "dado": resp})
    texto = (
        f"{alvo} decidido · estado={resp.get('estado')} · "
        f"decisao={resp.get('decisao') or '-'} · obra={resp.get('obra') or '-'}\n"
    )
    return ResultadoLote(texto)


def executar_encerrar_lote(cli: ClienteAcervo, resto: Sequence[str], *, ato: str = "encerrar") -> ResultadoLote:
    """Executa `acervo encerrar lote:<n>` (ou `apagar lote:<n>`) com suporte a `--se-sem-pendencia`."""
    pos, vals, bools = analisar_opcoes(
        ato,
        resto,
        com_valor=frozenset({"--pedido"}),
        sem_valor=frozenset({"--se-sem-pendencia", "--json"}),
    )
    if len(pos) != 1:
        cod = "argumento-ausente" if not pos else "argumento-extra"
        raise recusa_forma(ato, cod, " ".join(pos) or "(ausente)", f"Use `acervo {ato} lote:<n>`.")
    alvo = pos[0].strip()
    ref = alvo.removeprefix("lote:").strip()
    if not ref:
        raise recusa_forma(ato, "forma-invalida", alvo, f"Use `acervo {ato} lote:<n>`.")
    lote_ref = f"lote:{ref}" if not alvo.startswith("lote:") else alvo
    em_json = "--json" in bools

    if "--se-sem-pendencia" in bools:
        atual = cli.ler_lote(ref).dados
        pendentes_dec = int(atual.get("pendentes_decisao") or 0)
        estado = str(atual.get("estado") or "")
        if pendentes_dec > 0 or estado in _ESTADOS_ATIVOS:
            if em_json:
                return ResultadoLote(
                    "",
                    json_payload={
                        "ok": True,
                        "lote": str(atual.get("lote") or lote_ref),
                        "encerrado": False,
                        "motivo": "ha-pendencia",
                        "estado": estado,
                        "pendentes_decisao": pendentes_dec,
                    },
                )
            return ResultadoLote(f"{atual.get('lote') or lote_ref} mantido aberto · estado={estado} · aguardando_decisao={pendentes_dec}\n")

    cli.encerrar_lote(ref, idempotency_key=vals.get("--pedido"))
    if em_json:
        return ResultadoLote("", json_payload={"ok": True, "lote": lote_ref, "encerrado": True})
    return ResultadoLote(f"{lote_ref} encerrado\n")
