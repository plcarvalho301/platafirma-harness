"""Caminho rapido em processo para `busca buscar` sem carregar bin/motor inteiro (DT 1869)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

_RAIZ = Path(__file__).resolve().parents[2]
_LIB = str(_RAIZ / "lib")
_MOTOR_DIR = str(_RAIZ / "bin" / "_motor")
for _p in (_LIB, _MOTOR_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import consulta  # noqa: E402
import fichas_operacionais  # noqa: E402
import oplog  # noqa: E402
import raizes  # noqa: E402
import retorno  # noqa: E402

SPEC = "verbo motor"
PARTICOES = ("biblioteca",)
_SINONIMOS = {"obra": "biblioteca"}
_PARTICOES_REMOVIDAS = ("casa", "log", "registro")
_CANON_INSTANCIA = "/srv/platafirma/casa/"
EIXOS_FILTRO = ("dominio", "subdominio", "frente", "colecao", "conceito")
ORIGENS = ("abertura", "busca", "bench", "sombra", "autoteste", "previa")
ORIGENS_LITERAIS = ("abertura", "bench", "sombra", "autoteste")


def _seguro(rel: str, segmentos: int | None = None) -> bool:
    partes = (rel or "").split("/")
    if not rel or rel.startswith("/") or ".." in partes or any(x.startswith(".") for x in partes):
        return False
    return segmentos is None or len(partes) == segmentos


def _na_instancia(valor: str) -> str:
    valor = valor or ""
    if valor.startswith(_CANON_INSTANCIA):
        resto = valor[len(_CANON_INSTANCIA):]
        return str(raizes.instancia() / resto) if _seguro(resto) else ""
    return str(raizes.instancia() / valor) if _seguro(valor) else ""


def _token_da(inst: dict[str, Any]) -> str:
    nome = inst.get("token_em") or ""
    arq = (
        str(raizes.instancia() / "segredos" / nome)
        if _seguro(nome, 2)
        else _na_instancia(nome)
        if nome.startswith(_CANON_INSTANCIA + "segredos/")
        else ""
    )
    if not arq:
        print(
            f"motor: token_em do registro deve ser um segredo da instancia "
            f"(segredos/<stack>/<NOME>), veio {nome!r}",
            file=sys.stderr,
        )
        sys.exit(1)
    try:
        with open(arq, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError as exc:
        print(
            f"motor: segredo {nome} ilegivel ({type(exc).__name__}) "
            f"— grave com `seg segredo gravar {nome}`",
            file=sys.stderr,
        )
        sys.exit(1)


def _erro_do_filtro(bruto: bytes) -> str | None:
    try:
        dado = json.loads(bruto.decode("utf-8", "replace"))
    except ValueError:
        return None
    msg = (dado.get("erro") or dado.get("detail")) if isinstance(dado, dict) else None
    return msg if isinstance(msg, str) and msg.startswith("filtro:") else None


def _trata_erro_http(exc: Exception, contexto: str = "motor") -> None:
    if isinstance(exc, urllib.error.HTTPError):
        corpo = ""
        bruto = b""
        try:
            bruto = exc.read(4000)
            corpo = bruto[:200].decode("utf-8", "replace").strip()
        except Exception:  # noqa: BLE001
            pass
        if exc.code == 400 and _erro_do_filtro(bruto):
            print(f"{contexto}: {_erro_do_filtro(bruto)}", file=sys.stderr)
            sys.exit(2)
        motivo = f"HTTP {exc.code}"
        if corpo:
            motivo += f" — {corpo}"
        elif exc.reason:
            motivo += f" — {exc.reason}"
        print(f"{contexto}: {motivo}", file=sys.stderr)
    elif isinstance(exc, urllib.error.URLError):
        if isinstance(exc.reason, TimeoutError):
            raise exc.reason
        print(f"{contexto}: erro de rede — {exc.reason}", file=sys.stderr)
    else:
        print(f"{contexto}: {exc}", file=sys.stderr)
    sys.exit(3)


def _http(url: str, tok: str, corpo: dict[str, Any] | None = None, timeout: float = 300) -> Any:
    req = urllib.request.Request(
        url,
        data=json.dumps(corpo).encode() if corpo is not None else None,
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except (urllib.error.HTTPError, urllib.error.URLError) as exc:
        _trata_erro_http(exc, "motor")
        return None


def _resolve_particao(argv: list[str]) -> tuple[str, list[str]]:
    if argv and argv[0] in _PARTICOES_REMOVIDAS:
        sys.stderr.write(
            f"motor buscar: particao '{argv[0]}' foi removida do motor (#4425) — o motor atende apenas 'biblioteca'.\n"
            f"  Para consultar e ler documentos da casa, use `busca consultar` e `busca ler`.\n"
        )
        sys.exit(2)
    if argv and (argv[0] in PARTICOES or argv[0] in _SINONIMOS):
        return _SINONIMOS.get(argv[0], argv[0]), argv[1:]
    sys.stderr.write(
        f"motor buscar: sem particao — a forma conforme e "
        f"`motor <inst> buscar <particao> ...` (particoes: {', '.join(PARTICOES)}).\n"
        f"  assumindo 'biblioteca'; declare a particao.\n  {SPEC}\n"
    )
    return "biblioteca", argv


def _recusa_filtro(msg: str) -> None:
    print(f"buscar: {msg}", file=sys.stderr)
    sys.exit(2)


def _le_filtro_flag(v: str) -> tuple[str, list[str]]:
    eixo, sep, resto = v.partition("=")
    eixo = eixo.strip()
    validos = ", ".join(EIXOS_FILTRO)
    if not sep:
        _recusa_filtro(f"--filtro quer eixo=valor[,valor], recebi {v!r}. eixos validos: {validos}.")
    if eixo not in EIXOS_FILTRO:
        _recusa_filtro(f"--filtro: eixo {eixo!r} desconhecido. eixos validos: {validos}.")
    valores = [x.strip() for x in resto.split(",") if x.strip()]
    if not valores:
        _recusa_filtro(f"--filtro {eixo}= sem valor. Passe {eixo}=valor[,valor].")
    return eixo, valores


def _le_juncao_flag(v: str) -> str:
    if v not in ("e", "ou"):
        _recusa_filtro(f"--juncao aceita e|ou, recebi {v!r}.")
    return v


def _confere_filtro(filtros: dict[str, list[str]], juncao: str | None, particao: str) -> dict[str, Any] | None:
    if not filtros and juncao is None:
        return None
    if particao != "biblioteca":
        _recusa_filtro(
            f"o filtro não vale na {particao}: só a biblioteca tem domínio, frente, coleção e conceito."
        )
    if juncao is not None:
        if len(filtros) < 2:
            _recusa_filtro(
                f"a junção pede dois eixos, e veio {len(filtros)}. Passe dois --filtro de eixos "
                f"diferentes ou tire a --juncao."
            )
        if juncao == "ou" and "conceito" not in filtros:
            _recusa_filtro(
                "--juncao ou pede o eixo conceito, e faltou o conceito: a «ou» junta o conceito "
                "ao resto. Passe --filtro conceito=<slug>."
            )
    objeto: dict[str, Any] = {eixo: list(v) for eixo, v in filtros.items()}
    if juncao is not None:
        objeto["juncao"] = juncao
    return objeto


def _monta_consulta(texto: str, sem_lint: bool) -> dict[str, Any]:
    chapeu = consulta.chapeu_vestido()
    cadeira = (os.environ.get("PF_CADEIRA") or "").strip()
    if not sem_lint:
        aviso = consulta.lint(texto)
        if aviso:
            print(consulta.mensagem_de_aviso(*aviso), file=sys.stderr)
    rotulos = consulta.rotulos_do_chapeu(cadeira, chapeu, necessidade=texto)
    return consulta.consulta(texto, chapeu, rotulos, lint_desligado=sem_lint)


def _emite_consulta(nome: str, corpo: dict[str, Any], resp: Any, dur_ms: int) -> None:
    try:
        n_hits = None
        if isinstance(resp, dict):
            for chave in ("fontes", "hits", "resultados", "itens"):
                v = resp.get(chave)
                if isinstance(v, list):
                    n_hits = len(v)
                    break
        linha: dict[str, Any] = {
            "ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "instancia": os.environ.get("OPS_NAME", "-"),
            "usuario": os.environ.get("USER", "claudinho"),
            "sessao": os.environ.get("PF_SESSAO", "-"),
            "ordem_id": corpo.get("ordem_id") or os.environ.get("PF_ORDEM_ID", "-"),
            "tool": "motor",
            "evento": "consulta",
            "motor": nome,
            "cadeira": os.environ.get("PF_CADEIRA", "-"),
            "chapeu": os.environ.get("PF_CHAPEU", "-"),
            "particao": corpo.get("particao"),
            "origem_consulta": corpo.get("origem"),
            "k": corpo.get("k"),
            "conceito": corpo.get("conceitos"),
            "n_hits": n_hits,
            "dur_ms": dur_ms,
        }
        bloco = corpo.get("consulta") if isinstance(corpo.get("consulta"), dict) else None
        pergunta = (bloco["necessidade"] if bloco else corpo.get("pergunta")) or ""
        linha["query"] = pergunta[:2000]
        linha["query_bytes"] = len(pergunta.encode("utf-8"))
        if bloco:
            linha["montagem"] = {
                "n_rotulos": len(bloco["rotulos"]),
                "n_perguntas": len(bloco["perguntas"]),
                "lint": bloco.get("lint"),
            }
        oplog.emitir(linha)
    except Exception:  # noqa: BLE001
        pass


def _cmd_buscar_rag(inst: dict[str, Any], argv: list[str], *, timeout: float) -> None:
    uso = (
        'motor <inst> buscar <particao> --necessidade "<uma frase que nomeia o assunto pelo termo do acervo>" '
        "[--sem-lint] [--k N] [--texto trecho|secao|nenhum (padrao: trecho)] [--conceito <slug>] "
        "[--ordem-id <id>] [--geracao <id|gN>] [--origem " + "|".join(ORIGENS) + "]\n"
        "  filtro: [--filtro eixo=v1,v2 ...] [--juncao e|ou]; eixos: "
        + ", ".join(EIXOS_FILTRO)
        + "; dois valores no mesmo eixo valem por ou, dois eixos por e; --juncao ou junta o conceito ao resto; "
        "so na biblioteca; [--json] e a saida de sempre, o JSON cru\n"
        '  posicional: motor <inst> buscar <particao> "<frase>" passa pelo mesmo lint; '
        "--origem " + "|".join(ORIGENS_LITERAIS) + " manda o texto literal, sem lint nem montagem\n  " + SPEC
    )
    if not argv and sys.stdin.isatty():
        print(uso, file=sys.stderr)
        sys.exit(2)

    particao, resto = _resolve_particao(argv)
    corpo: dict[str, Any] = {"particao": particao, "texto": "trecho"}
    conceitos: list[str] = []
    filtros: dict[str, list[str]] = {}
    juncao: str | None = None
    palavras: list[str] = []
    necessidade: str | None = None
    sem_lint = False
    previa = False
    i = 0
    while i < len(resto):
        a = resto[i]
        if a == "--json":
            i += 1
            continue
        if a == "--sem-lint":
            sem_lint = True
            i += 1
            continue
        if a == "--previa":
            previa = True
            i += 1
            continue
        if a == "--rastro":
            corpo["rastro"] = True
            i += 1
            continue
        if a.startswith("--"):
            nome = a[2:]
            if nome not in (
                "k", "texto", "conceito", "ordem-id", "origem", "geracao",
                "necessidade", "piso", "piso-revisor", "instrucao", "filtro", "juncao",
            ):
                print(
                    "buscar: flag desconhecida " + repr(a)
                    + ". conhecidas: --necessidade, --sem-lint, --k, --texto, --conceito, --ordem-id,"
                    " --origem, --geracao, --previa, --rastro, --piso, --piso-revisor, --instrucao,"
                    " --filtro, --juncao, --json.\n  " + uso,
                    file=sys.stderr,
                )
                sys.exit(2)
            if i + 1 >= len(resto) or resto[i + 1].startswith("--"):
                print("buscar: a flag " + repr(a) + " exige um valor.\n  " + uso, file=sys.stderr)
                sys.exit(2)
            v = resto[i + 1]
            if nome == "conceito":
                conceitos.append(v)
            elif nome == "ordem-id":
                corpo["ordem_id"] = v
            elif nome == "geracao":
                corpo["geracao"] = v
            elif nome == "necessidade":
                necessidade = v
            elif nome == "origem":
                if v not in ORIGENS:
                    print("buscar: --origem aceita " + "|".join(ORIGENS) + ", recebi " + repr(v) + ".", file=sys.stderr)
                    sys.exit(2)
                corpo["origem"] = v
            elif nome in ("piso", "piso-revisor"):
                if "," in v:
                    print(f"buscar: --{nome} {v!r} tem virgula decimal; a previa pede ponto (0.61).", file=sys.stderr)
                    sys.exit(2)
                try:
                    piso = float(v)
                except ValueError:
                    print(f"buscar: --{nome} exige numero, recebi {v!r}.", file=sys.stderr)
                    sys.exit(2)
                if not 0 < piso <= 1:
                    print(f"buscar: --{nome} vai de 0 (exclusivo) a 1, recebi {v!r}.", file=sys.stderr)
                    sys.exit(2)
                corpo["aviso_de_cobertura_fraca" if nome == "piso" else "aviso_com_revisor"] = piso
            elif nome == "filtro":
                eixo, vals = _le_filtro_flag(v)
                atual = filtros.setdefault(eixo, [])
                atual.extend(x for x in vals if x not in atual)
            elif nome == "juncao":
                juncao = _le_juncao_flag(v)
            elif nome == "instrucao":
                corpo["instrucao_da_pergunta"] = v
            elif nome == "k":
                try:
                    corpo["k"] = int(v)
                except ValueError:
                    print("buscar: --k exige inteiro, recebi " + repr(v) + ".", file=sys.stderr)
                    sys.exit(2)
            else:
                if v not in ("secao", "trecho", "nenhum"):
                    print("buscar: --texto aceita secao|trecho|nenhum, recebi " + repr(v) + ".", file=sys.stderr)
                    sys.exit(2)
                corpo["texto"] = v
            i += 2
        else:
            palavras.append(a)
            i += 1

    filtro = _confere_filtro(filtros, juncao, corpo["particao"])
    if filtro is not None:
        corpo["filtro"] = filtro
    if previa:
        if corpo.get("origem") not in (None, "previa"):
            print(
                "buscar: --previa e --origem " + corpo["origem"] + " juntos; a previa tem origem propria.\n  " + uso,
                file=sys.stderr,
            )
            sys.exit(2)
        corpo["origem"] = "previa"
    elif any(k in corpo for k in ("aviso_de_cobertura_fraca", "aviso_com_revisor", "instrucao_da_pergunta")):
        print(
            "buscar: --piso, --piso-revisor e --instrucao so valem na --previa (fora da serie de cobertura "
            "e da lista de consultas).\n  " + uso,
            file=sys.stderr,
        )
        sys.exit(2)
    if necessidade is not None and palavras:
        print("buscar: texto posicional e --necessidade juntos; use um so.\n  " + uso, file=sys.stderr)
        sys.exit(2)

    pergunta = ""
    if necessidade is not None:
        pergunta = necessidade.strip()
    elif palavras == ["-"]:
        pergunta = sys.stdin.read().strip()
    elif palavras:
        pergunta = " ".join(palavras)
    elif not sys.stdin.isatty():
        pergunta = sys.stdin.read().strip()

    if not pergunta:
        print("buscar: nenhuma pergunta informada via argumento ou stdin.\n  " + uso, file=sys.stderr)
        sys.exit(2)

    corpo.setdefault("origem", "busca")
    if corpo["origem"] in ORIGENS_LITERAIS:
        if necessidade is not None or sem_lint:
            print(
                "buscar: --origem " + corpo["origem"] + " manda o texto literal; --necessidade e "
                "--sem-lint so valem na origem busca.\n  " + uso,
                file=sys.stderr,
            )
            sys.exit(2)
        corpo["pergunta"] = pergunta
    else:
        bloco = _monta_consulta(pergunta, sem_lint)
        corpo["pergunta"] = bloco["perguntas"][0] if len(bloco["perguntas"]) == 1 else bloco["perguntas"]
        corpo["perguntas"] = bloco["perguntas"]
        corpo["consulta"] = bloco
        chapeu = bloco.get("chapeu")
        if chapeu:
            cadeira = (os.environ.get("PF_CADEIRA") or "").strip()
            rotulos = list(bloco.get("rotulos") or [])
            corpo["chapeu"] = {"cadeira": cadeira, "chapeu": chapeu, "rotulos": rotulos}

    sessao = os.environ.get("PF_SESSAO", "").strip()
    if sessao and sessao != "-":
        corpo.setdefault("sessao_id", sessao)
    ordem = os.environ.get("PF_ORDEM_ID", "").strip()
    if ordem and ordem != "-":
        corpo.setdefault("ordem_id", ordem)

    avisos_conceitos: list[str] = []
    tok = _token_da(inst)
    if conceitos:
        end_acervo = ((inst.get("enderecos") or {}).get("api_acervo") or "").strip().rstrip("/")
        if not end_acervo:
            import motor_enderecos

            end_acervo = motor_enderecos.api_acervo("rag")
        catalogo = _http(end_acervo + "/acervo/conceitos", tok, timeout=timeout)
        if catalogo.get("proximo"):
            print("buscar: catalogo de conceitos paginado; resolucao incompleta", file=sys.stderr)
            sys.exit(3)
        resolvidos, avisos_conceitos = retorno.resolver_conceitos(conceitos, catalogo["itens"])
        if resolvidos:
            corpo["conceitos"] = resolvidos
        for aviso in avisos_conceitos:
            print("buscar: " + aviso, file=sys.stderr)

    req = urllib.request.Request(
        inst["endpoint"],
        data=json.dumps(corpo).encode(),
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            bruto = r.read().decode()
    except (urllib.error.HTTPError, urllib.error.URLError) as exc:
        _trata_erro_http(exc, "motor")
        return
    dur_ms = int((time.monotonic() - t0) * 1000)
    try:
        resp = json.loads(bruto)
    except Exception:  # noqa: BLE001
        resp = None
    _emite_consulta("rag", corpo, resp, dur_ms)
    if isinstance(resp, dict):
        retorno.completar(resp, particao, corpo["texto"], avisos_conceitos)
        if corpo["texto"] == "nenhum":
            print("buscar: " + resp["aviso_texto"], file=sys.stderr)
        print(json.dumps(resp, ensure_ascii=False))
    else:
        print(bruto)


def executar_buscar_rag(
    args_norm: list[str],
    *,
    prazo_motor: float,
) -> tuple[int | None, bytes, bytes]:
    """Executa `motor rag buscar` no mesmo processo Python sem carregar o monolito bin/motor."""
    buf_out = io.StringIO()
    buf_err = io.StringIO()
    rc: int | None = 0
    with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
        try:
            try:
                inst = fichas_operacionais.ler_instancia("rag", com_ajustes=False)
            except fichas_operacionais.LeitorIndisponivel as exc:
                sys.stderr.write(f"motor: dependencia-indisponivel: {exc}\n")
                sys.exit(fichas_operacionais.SAIDA_DEPENDENCIA_INDISPONIVEL)
            if inst is None:
                from ajuda import servir as ajuda_servir

                sys.exit(ajuda_servir.recusar_ato("motor", "rag"))
            estado = inst.get("estado") or "sem-estado"
            if estado != "ativa":
                print(f"instancia 'rag' esta {estado} — nenhum ato aceito", file=sys.stderr)
                sys.exit(1)
            _cmd_buscar_rag(inst, args_norm, timeout=prazo_motor)
        except SystemExit as exc:
            code = exc.code
            if code is None:
                rc = 0
            elif isinstance(code, int):
                rc = code
            else:
                buf_err.write(str(code) + "\n")
                rc = 1
        except TimeoutError:
            rc = None
    return rc, buf_out.getvalue().encode("utf-8"), buf_err.getvalue().encode("utf-8")


_FLAGS_BUSCAR = frozenset({
    "--necessidade", "--sem-lint", "--k", "--texto", "--conceito", "--ordem-id",
    "--origem", "--geracao", "--previa", "--rastro", "--piso", "--piso-revisor",
    "--instrucao", "--filtro", "--juncao", "--json", "--explicar", "--sem-rerank",
    "--rerank", "--modelo", "--particao",
})
_REGRA_ATOS = "interface-de-verbo:busca §Atos"
_AVISO_PARTICAO_BIBLIOTECA = (
    "apenas a partição biblioteca foi varrida; "
    "fichário e documentos da casa ficam fora "
    "(use busca consultar para fichas e ops ler arvore-da-release para referências da casa)"
)


def _normalizar_args_rapido(args: list[str]) -> tuple[list[str] | None, Any]:
    from ajuda.servir import construir_recusa_flag
    from cliente_io.recusa import Recusa

    limpos: list[str] = []
    particao_pedida: str | None = None
    i = 0
    fim_flags = False
    while i < len(args):
        arg = args[i]
        if not fim_flags and arg == "--":
            fim_flags = True
            limpos.append(arg)
            i += 1
            continue
        if not fim_flags and (arg == "--particao" or arg.startswith("--particao=")):
            if "=" in arg:
                val = arg.split("=", 1)[1].strip()
                i += 1
            else:
                val = args[i + 1].strip() if i + 1 < len(args) else ""
                i += 2 if i + 1 < len(args) else 1
            if not val:
                return None, Recusa(
                    2, "flag-sem-valor", onde="--particao", recebido=arg, regra=_REGRA_ATOS,
                    cura="--particao exige valor (apenas 'biblioteca' segue no motor)",
                    proximo='busca buscar biblioteca --necessidade "termo"',
                )
            if val in {"biblioteca", "obra"}:
                particao_pedida = "biblioteca"
                continue
            if val == "casa":
                return None, Recusa(
                    2, "flag-invalida", onde="--particao", recebido=val, regra=_REGRA_ATOS,
                    cura="a partição 'casa' saiu do motor (#4425); consulte fichas e referências com busca consultar ou busca ler",
                    proximo="busca consultar --classe shape",
                )
            return None, Recusa(
                2, "flag-invalida", onde="--particao", recebido=val, regra=_REGRA_ATOS,
                cura="busca buscar opera na partição biblioteca; passe 'biblioteca' como primeiro argumento",
                proximo='busca buscar biblioteca --necessidade "termo"',
            )
        if not fim_flags and arg.startswith("--") and arg.split("=", 1)[0] not in _FLAGS_BUSCAR:
            return None, construir_recusa_flag("busca", "buscar", arg)
        limpos.append(arg)
        i += 1
    if particao_pedida:
        if not limpos or limpos[0] != particao_pedida:
            limpos = [particao_pedida, *limpos]
    elif not limpos or limpos[0] not in {"biblioteca", "obra", "casa", "log", "registro"}:
        limpos = ["biblioteca", *limpos]
    return limpos, None


def _anotar_aviso_rapido(dados: bytes) -> bytes:
    if not dados or not dados.strip():
        return dados
    texto = dados.decode("utf-8", "replace")
    try:
        parsed = json.loads(texto)
    except json.JSONDecodeError:
        if _AVISO_PARTICAO_BIBLIOTECA in texto:
            return dados
        return (texto.rstrip("\n") + f"\naviso: {_AVISO_PARTICAO_BIBLIOTECA}\n").encode("utf-8")
    if not isinstance(parsed, dict):
        return dados
    aviso_atual = parsed.get("aviso")
    if isinstance(aviso_atual, str) and aviso_atual.strip():
        if _AVISO_PARTICAO_BIBLIOTECA not in aviso_atual:
            parsed["aviso"] = f"{aviso_atual.strip()} · {_AVISO_PARTICAO_BIBLIOTECA}"
    else:
        parsed["aviso"] = _AVISO_PARTICAO_BIBLIOTECA
    return (json.dumps(parsed, ensure_ascii=False) + "\n").encode("utf-8")


def executar_cli_buscar_rapido(args: list[str], *, prazo_motor: float = 120.0) -> int:
    """Entrada CLI leve de `busca buscar` sem importar catalogo_db nem os demais atos (DT 1869)."""
    args_norm, rec = _normalizar_args_rapido(args)
    if rec is not None or args_norm is None:
        from cliente_io.recusa import escrever_lista

        return escrever_lista([rec] if rec is not None else [], fluxo=sys.stderr)
    rc, out_b, err_b = executar_buscar_rag(args_norm, prazo_motor=prazo_motor)
    if rc is None:
        from cliente_io.recusa import Recusa, escrever_lista

        recusa = Recusa(
            5, "prazo-estourado", onde="buscar", recebido=" ".join(args), regra=_REGRA_ATOS,
            cura="a busca pelo sentido excedeu o prazo de espera", proximo='busca buscar "termo"',
        )
        return escrever_lista([recusa], fluxo=sys.stderr)
    stdout_final = _anotar_aviso_rapido(out_b) if rc == 0 else out_b
    if stdout_final:
        sys.stdout.buffer.write(stdout_final)
        sys.stdout.buffer.flush()
    if err_b:
        sys.stderr.buffer.write(err_b)
        sys.stderr.buffer.flush()
    return rc
