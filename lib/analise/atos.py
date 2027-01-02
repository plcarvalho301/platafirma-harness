"""Orquestra os atos e mantém separado o contexto confiável do código da receita."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from psycopg import Connection

    from .publicacao import Catalogo
import argparse
import io
import json
import os
import shutil

from . import (
    Falha,
    ambiente,
    comparacao,
    exigir,
    gravar_atomico,
    hash_arquivo,
    json_canonico,
    nome_seguro,
    relativo,
)
from .extrator import conectar, extrair, resolver_corte, resolver_inicio
from .manifesto import fase, identidade_receita
from .materializacao import materializar
from .publicacao import Catalogo, novo
from .receita import carregar, parametros, pre_voo
from .supervisor import admitir
from .unidade import executar


class MotorAnalise:
    def __init__(
        self,
        *,
        raiz: Path,
        conhecimento: Path,
        registro: dict,
        instancia: Path,
        sujeito: str,
        sessao: str,
        ordem: str,
        cadeira: str = "",
        conexao: Callable[..., Connection] = conectar,
        construtor: Callable[..., tuple[Path, dict]] = ambiente.construir,
    ) -> None:
        self.raiz, self.conhecimento, self.registro = (
            Path(raiz),
            Path(conhecimento),
            registro,
        )
        self.instancia = Path(instancia)
        self.sujeito, self.sessao, self.ordem = sujeito, sessao, ordem
        self.cadeira = cadeira
        self.conexao = conexao
        self.construtor = construtor
        self.cache = self.instancia / "var/analise/ambientes"
        self.controle = self.instancia / "var/analise"
        self.tmp = self.instancia / "var/tmp"

    def catalogo(self) -> Catalogo:
        return Catalogo(self.conexao("destino"), self.sujeito, self.cadeira)

    def receita(self, slug: str, ato: str) -> tuple[Path, dict, dict]:
        nome_seguro(slug)
        reg = self.registro.get(slug)
        exigir(reg, "receita-fora-do-registro")
        exigir(
            reg["repositorio"] == "platafirma-conhecimento", "repositorio-nao-aceito"
        )
        import re

        servida = self.conhecimento.resolve()
        pasta = relativo(servida, reg["caminho"])
        exigir(pasta.is_dir(), "receita-ausente-na-release", 3)
        origens_arquivo = relativo(servida, "analise/origens.yaml")
        r = carregar(pasta, ato, origens_arquivo=origens_arquivo)
        exigir(r["tipo"] == reg["tipo"], "tipo-do-registro-diverge")
        if reg.get("arquivos"):
            for nome, sha in reg["arquivos"].items():
                exigir(
                    hash_arquivo(relativo(pasta, nome)) == sha,
                    "receita-diverge-do-registro",
                    5,
                )
        reg_servido = dict(reg)
        if re.fullmatch(r"[0-9a-f]{40}", servida.name):
            reg_servido["versao"] = servida.name
        return pasta, r, reg_servido

    def rodar(
        self,
        ato: str,
        slug: str | None = None,
        *,
        base_id: str | None = None,
        corte: datetime | None = None,
        params: list[str] = (),
        origem: str | None = None,
        reler: bool = False,
    ) -> tuple[int, dict]:
        catalogo = None
        ex = novo("ex")
        work = self.tmp / self.ordem / "analise" / ex
        manifesto = {}
        abriu = False
        try:
            original = None
            inicio = None
            if origem:
                catalogo = self.catalogo()
                original = catalogo.execucao(origem)
                old = original["manifesto"]
                exigir(not reler or old["ato"] == "preparar", "reler-so-preparacao")
                slug = old["slug"]
                ato = old["ato"]
                base_id = old.get("base_consumida")
                pasta = Path(old["trabalho"]) / "receita"
                exigir(pasta.is_dir(), "receita-guardada-vencida", 5)
                origens_arquivo = Path(old["trabalho"]) / "origens.yaml"
                reg = old["receita_registro"]
                r = carregar(pasta, ato, origens_arquivo=origens_arquivo)
                exigir(
                    identidade_receita(pasta, reg) == old["receita"],
                    "receita-guardada-adulterada",
                    5,
                )
                parametros_resolvidos = old["parametros"]
                corte = old.get("corte")
                inicio = old.get("inicio")
            else:
                pasta, r, reg = self.receita(slug, ato)
                parametros_resolvidos = parametros(r, params)
            base = None
            if ato == "montar":
                exigir(base_id, "base-ausente")
                catalogo = catalogo or self.catalogo()
                base = catalogo.objeto(base_id)
                exigir(
                    base["tipo"] == "base" and base["receita"] in r["base"]["receitas"],
                    "base-nao-aceita",
                )
                pre_voo(r, base["n"])
            else:
                pre_voo(r)
                corte = resolver_corte(r, corte)
                inicio = resolver_inicio(r, corte, parametros_resolvidos, inicio)
            # Construção não vê origem, destino, credencial ou dado.
            amb, amb_ident = self.construtor(pasta, self.cache)
            catalogo = catalogo or self.catalogo()
            with admitir(self.controle, self.tmp):
                from .coleta import recuperar_orfas

                recuperar_orfas(catalogo)
                work.mkdir(parents=True, mode=0o700)
                work.chmod(0o700)
                entrada = work / "entrada"
                entrada.mkdir(mode=0o700)
                saida = work / "saida"
                saida.mkdir(mode=0o700)
                snapshot = work / "receita"
                shutil.copytree(
                    pasta,
                    snapshot,
                    ignore=shutil.ignore_patterns("__pycache__", ".venv", ".git"),
                )
                if ato == "preparar":
                    origens_src = (
                        Path(old["trabalho"]) / "origens.yaml"
                        if original
                        else relativo(self.conhecimento.resolve(), "analise/origens.yaml")
                    )
                    if origens_src.is_file():
                        shutil.copy2(origens_src, work / "origens.yaml")
                manifesto = {
                    "versao_formato": 1,
                    "ato": ato,
                    "slug": slug,
                    "execucao_id": ex,
                    "execucao_origem": origem,
                    "unidade": os.getenv("PF_ANALISE_UNIDADE"),
                    "receita": identidade_receita(snapshot, reg),
                    "receita_registro": reg,
                    "pergunta": r["pergunta"],
                    "caso": r["caso"],
                    "le_fala_do_dono": r["le_fala_do_dono"],
                    "ambiente": amb_ident,
                    "politica_isolamento": "systemd-rede+bwrap-arquivos-v1",
                    "serializacao": r["serializacao"],
                    "versao_serializacao": 1,
                    "parametros": parametros_resolvidos,
                    "semente": r.get("semente"),
                    "populacao": r["populacao"],
                    "sujeito": self.sujeito,
                    "sessao": self.sessao,
                    "ordem": self.ordem,
                    "trabalho": str(work),
                    "corte": str(corte) if corte else None,
                    "inicio": str(inicio) if inicio else None,
                    "base_consumida": base_id,
                    "fases": {},
                }
                if "etapa_do_processo" in r:
                    manifesto["etapa_do_processo"] = r["etapa_do_processo"]
                if "medida" in r:
                    manifesto["medida"] = r["medida"]
                if ato == "preparar":
                    manifesto["origens"] = [
                        {
                            "origem": b["origem"],
                            "conjunto_de_dados": b["conjunto_de_dados"],
                            "distribuicao": b["distribuicao"],
                            "substrato": b["substrato"],
                            "tabelas": b["tabelas"],
                        }
                        for b in r["origens"]
                    ]
                elif base is not None:
                    origens_base = base["manifesto"].get("origens")
                    if origens_base is not None:
                        manifesto["origens"] = origens_base
                catalogo.abrir_execucao(
                    ex, "refazer" if origem else ato, self.sessao, self.ordem, origem
                )
                abriu = True
                with fase(manifesto, "materializar" if base else "extrair") as medida:
                    if base:
                        entradas = materializar(catalogo, base, r, entrada)
                    elif original and not reler:
                        entradas = old["entradas"]
                        anterior = Path(old["trabalho"]) / "entrada"
                        for nome, meta in entradas.items():
                            arq = anterior / (nome + ".csv")
                            exigir(
                                arq.is_file() and hash_arquivo(arq) == meta["sha256"],
                                "extracao-vencida-ou-adulterada",
                                5,
                            )
                            shutil.copy2(arq, entrada / arq.name)
                    else:
                        entradas = extrair(
                            self.conexao("origem"),
                            r,
                            snapshot,
                            entrada,
                            corte,
                            inicio=inicio,
                        )
                    manifesto["entradas"] = entradas
                    medida["bytes"] = sum(m["bytes"] for m in entradas.values())
                gravar_atomico(
                    entrada / "parametros.json", json_canonico(parametros_resolvidos)
                )
                (entrada / "parametros.json").chmod(0o400)
                with fase(manifesto, "calcular") as medida:
                    rc, m = executar(
                        [
                            str(amb / "bin/python"),
                            "-I",
                            "-B",
                            "/executor.py",
                            r["codigo"],
                        ],
                        pasta=snapshot,
                        entrada=entrada,
                        saida=saida,
                        ambiente=amb,
                    )
                    medida.update(m)
                if rc == 1:
                    reprov = saida / "reprovacao"
                    exigir(
                        reprov.is_file()
                        and not reprov.is_symlink()
                        and reprov.stat().st_size <= 128,
                        "reprovacao-invalida",
                        4,
                    )
                    codigo = reprov.read_text().strip()
                    exigir(
                        codigo in {d["codigo"] for d in r.get("reprovacoes", [])},
                        "reprovacao-nao-declarada",
                        4,
                    )
                    raise Falha(1, "dado-reprovado:" + codigo)
                exigir(
                    rc == 0, "calculo-recusado" if rc == 4 else "calculo-incompleto", rc
                )
                if origem:
                    from .serializacao import canonizar

                    esperados = {
                        t["nome"] + ".csv" for t in r["saidas"].get("tabelas", [])
                    }
                    esperados |= {
                        (p if isinstance(p, str) else p["nome"]) + ".png"
                        for p in r["saidas"].get("projecoes", [])
                    }
                    exigir(
                        {p.name for p in saida.iterdir()} == esperados,
                        "saida-nao-declarada",
                        4,
                    )
                    manifesto["saidas"] = {}
                    for t in r["saidas"].get("tabelas", []):
                        arq = saida / (t["nome"] + ".csv")
                        exigir(
                            not arq.is_symlink() and arq.is_file(),
                            "saida-nao-regular",
                            4,
                        )
                        c = canonizar(arq, t, r["serializacao"])
                        manifesto["saidas"][t["nome"]] = {
                            k: v for k, v in c.items() if k != "conteudo"
                        }
                    for p in r["saidas"].get("projecoes", []):
                        nome = p if isinstance(p, str) else p["nome"]
                        from .projecao import canonizar_png
                        arq=saida/(nome+".png")
                        exigir(not arq.is_symlink() and arq.is_file(),"saida-nao-regular",4)
                        imagem=canonizar_png(arq)
                        manifesto["saidas"][nome]={k:v for k,v in imagem.items() if k!="conteudo"}
                    manifesto["expires_at"] = old["expires_at"]
                    manifesto["guarda"] = old["guarda"]
                    rc, camada = comparacao.comparar(old, manifesto)
                    catalogo.concluir(
                        ex, "divergente" if rc else "pronta", manifesto, camada
                    )
                    return rc, {
                        "execucao_id": ex,
                        "estado": "divergente" if rc else "igual",
                        "causa": camada,
                        "expires_at": manifesto["expires_at"],
                    }
                objeto = catalogo.publicar(ex, r, slug, saida, manifesto, base)
                return 0, {
                    "execucao_id": ex,
                    "base_id": objeto if not base else base_id,
                    "resultado_id": objeto if base else None,
                    "estado": "pronta",
                    "expires_at": manifesto["expires_at"],
                    "manifesto": manifesto,
                }
        except Falha as e:
            if abriu:
                catalogo.concluir(
                    ex, "reprovada" if e.exit == 1 else "incompleta", manifesto, e.causa
                )
            return e.exit, {
                "execucao_id": ex if abriu else None,
                "estado": "reprovada" if e.exit == 1 else "incompleta",
                "causa": e.causa,
                "correcao": e.correcao,
            }
        except Exception:
            if abriu:
                catalogo.concluir(ex, "incompleta", manifesto, "executor-incompleto")
            raise
        finally:
            if catalogo is not None:
                catalogo.conn.close()


_ATOS_ANALISE = frozenset({
    "consultar", "carregar", "preparar", "montar", "refazer", "ler",
    "listar", "descartar", "entregar", "travar", "bancos", "museu",
})


class _ErroFlagParser(Exception):
    def __init__(self, flag: str) -> None:
        super().__init__(flag)
        self.flag = flag


class _ErroArgumentoExcedente(Exception):
    def __init__(self, excedente: str) -> None:
        super().__init__(excedente)
        self.excedente = excedente


class _ErroSintaxeParser(Exception):
    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        if "unrecognized arguments:" in message:
            resto = message.split("unrecognized arguments:", 1)[1].strip().split()
            if resto and resto[0].startswith("-"):
                raise _ErroFlagParser(resto[0])
            if resto:
                raise _ErroArgumentoExcedente(" ".join(resto))
        if "expected one argument" in message or "are required:" in message:
            raise _ErroSintaxeParser("argumento-ausente", message)
        raise _ErroSintaxeParser("forma-invalida", message)


def parser() -> Parser:
    p = Parser(add_help=False)
    p.add_argument("ato", nargs="?")
    p.add_argument("alvo", nargs="?")
    p.add_argument("destino", nargs="?")
    p.add_argument("--ajuda", action="store_true")
    p.add_argument("--guia")
    p.add_argument("--base")
    p.add_argument("--receita")
    p.add_argument("--corte")
    p.add_argument("--param", action="append", default=[])
    p.add_argument("--reler", action="store_true")
    p.add_argument("--bancada")
    p.add_argument("--tabela")
    p.add_argument("--linhas", default="1-50")
    p.add_argument("--projecao")
    p.add_argument("--arquivo")
    p.add_argument("--formato")
    p.add_argument("--modo", default="substituir")
    p.add_argument("--sql")
    p.add_argument("--limite", type=int)
    return p


def runtime() -> MotorAnalise:
    from raizes import instancia, release

    raiz = Path(__file__).resolve().parents[2]
    try:
        reg = json.loads((raiz / "registro/analise-receitas.json").read_text())
    except (OSError, ValueError):
        raise Falha(3, "registro-ausente") from None
    exigir(
        os.getenv("PF_SUJEITO") and os.getenv("PF_SESSAO") and os.getenv("PF_ORDEM_ID"),
        "identidade-ausente",
        4,
    )
    return MotorAnalise(
        raiz=raiz,
        conhecimento=release() / "conhecimento",
        registro=reg,
        instancia=instancia(),
        sujeito=os.environ["PF_SUJEITO"],
        sessao=os.environ["PF_SESSAO"],
        ordem=os.environ["PF_ORDEM_ID"],
        cadeira=os.environ.get("PF_CADEIRA", ""),
    )


def _ler(motor: MotorAnalise, cat: Catalogo, ato: str, a: argparse.Namespace) -> dict:
    """Bloco de `analise ler`: um objeto pelo id, ou a última montagem com `--receita` sem id.

    Sem montagem que o sujeito leia, volta `estado: sem-montagem`.
    """
    from .leitura import ler

    if not a.alvo and a.receita:
        nome_seguro(a.receita)
        ultimo = cat.ultimo_resultado(a.receita)
        if not ultimo:
            return {"estado": "sem-montagem", "receita": a.receita}
        return {"estado": "pronta", "receita": a.receita, **ultimo}
    exigir(a.alvo, "objeto-ausente")
    return ler(cat, a.alvo, a.tabela, a.linhas, a.projecao, motor.tmp / motor.ordem)


def _ato_desfechante(ato: str | None, args_ns: argparse.Namespace | None) -> str:
    if ato == "bancos":
        return "ler" if (args_ns is not None and getattr(args_ns, "alvo", None)) else "listar"
    if ato == "museu":
        sub = getattr(args_ns, "alvo", None) if args_ns is not None else None
        return {"tombar": "despachar", "ler": "ler", "listar": "listar"}.get(sub or "", "ler")
    mapa = {
        "preparar": "despachar",
        "montar": "despachar",
        "refazer": "verificar",
        "descartar": "apagar",
        "carregar": "criar",
    }
    return mapa.get(ato or "", ato or "consultar")


def _recusa_origem_analise(
    causa_base: str,
    detalhe: str,
    onde: str,
    correcao: str,
) -> object | None:
    from cliente_io.recusa import Recusa

    if causa_base == "origem-desconhecida":
        return Recusa(
            saida=2,
            codigo="origem-desconhecida",
            onde=onde,
            recebido=detalhe,
            fatos={"origem": detalhe} if detalhe else {},
        )
    if causa_base == "substrato-sem-ficha":
        return Recusa(
            saida=2,
            codigo="substrato-sem-ficha",
            onde=onde,
            recebido=detalhe,
            cura=correcao,
            fatos={"substrato": detalhe} if detalhe else {},
        )
    return None


def _recusa_consulta_analise(
    causa_base: str,
    detalhe: str,
    onde: str,
    correcao: str | None,
) -> object | None:
    from cliente_io.recusa import Recusa

    if causa_base == "sql-invalido":
        return Recusa(
            saida=2,
            codigo="sql-invalido",
            onde=onde,
            recebido=detalhe,
            fatos={k: v for k, v in (("banco", detalhe), ("motivo", correcao)) if v},
        )
    if causa_base == "banco-fora-do-registro":
        return Recusa(
            saida=1,
            codigo="banco-inexistente",
            onde=onde,
            recebido=detalhe,
            fatos={"banco": detalhe} if detalhe else {},
        )
    if causa_base == "banco-fora-da-consulta":
        if detalhe == "analise":
            cura = (
                "As tabelas internas do banco analise ficam fora de consulta SQL; "
                "leia bases e resultados publicados em busca ler-analise ou liste execuções em dados listar analise."
            )
            proximo = "dados listar analise"
        else:
            cura = (
                "Leia cards pelo verbo tarefas; para analisar cards, prepare a vista por receita "
                "com dados despachar analise preparar <receita>."
            )
            proximo = "tarefas listar"
        return Recusa(
            saida=2,
            codigo="banco-fora-da-consulta",
            onde=onde,
            recebido=detalhe,
            regra="verbo:dados#o-que-trava",
            cura=cura,
            proximo=proximo,
            fatos={"banco": detalhe} if detalhe else {},
        )
    if causa_base == "tabela-fora-da-superficie":
        prefixo = f"{correcao} está" if correcao else "A tabela consultada está"
        return Recusa(
            saida=2,
            codigo="tabela-fora-da-superficie",
            onde=onde,
            recebido=detalhe,
            regra="verbo:dados#o-que-trava",
            cura=(
                f"{prefixo} fora das vistas de leitura do banco {detalhe}. "
                f"Consulte apenas as vistas listadas em dados ler banco {detalhe}."
            ),
            proximo=f"dados ler banco {detalhe}" if detalhe else "dados listar banco",
            fatos={k: v for k, v in (("banco", detalhe), ("alvo", correcao)) if v},
        )
    if causa_base == "consulta-estourou-prazo":
        from .consulta import PRAZO_CONSULTA_S

        return Recusa(
            saida=2,
            codigo="consulta-estourou-prazo",
            onde=onde,
            recebido=detalhe,
            fatos={k: v for k, v in (("banco", detalhe), ("prazo_s", str(PRAZO_CONSULTA_S))) if v},
        )
    return None


def _recusa_museu(
    causa_base: str,
    detalhe: str,
    onde: str,
    correcao: str,
) -> object | None:
    """Recusas do museu: peça nunca tombada e tombamento cuja contagem não fecha."""
    from cliente_io.recusa import Recusa

    if causa_base == "peca-fora-do-museu":
        card_aberto = detalhe.startswith("card:")
        return Recusa(
            saida=1,
            codigo="peca-fora-do-museu",
            onde=onde,
            recebido=detalhe,
            regra="verbo:dados",
            cura=(
                f"{detalhe} nunca foi tombada no museu. Card aberto se lê pelo verbo tarefas; "
                "card encerrado ou documento datado ainda não tombado entra por dados despachar museu tombar."
            ),
            proximo="tarefas ler " + detalhe.removeprefix("card:") if card_aberto else "dados listar museu",
            fatos={"chave": detalhe} if detalhe else {},
        )
    if causa_base == "tombamento-divergente":
        fatos = {"conjunto": detalhe} if detalhe else {}
        for par in (correcao or "").split(";"):
            nome, _, valor = par.partition("=")
            if nome and valor:
                fatos[nome] = valor
        return Recusa(
            saida=1,
            codigo="tombamento-divergente",
            onde=onde,
            recebido=detalhe,
            regra="verbo:dados",
            cura=(
                f"O tombamento de {detalhe} fechou divergente: lidas {fatos.get('lidas', '?')}, "
                f"gravadas {fatos.get('gravadas', '?')}, repetidas {fatos.get('repetidas', '?')} e "
                f"presentes no museu {fatos.get('presentes', '?')}. O registro da carga ficou em dados listar museu."
            ),
            proximo="dados listar museu",
            fatos=fatos,
        )
    return None


def _recusa_uso_analise(
    verbo_desf: str,
    ato_desf: str,
    causa_base: str,
    alvo: str,
    onde: str,
) -> object | None:
    from ajuda.servir import (
        construir_recusa_argumento_ausente,
        construir_recusa_valor_fora_da_lista,
    )

    if causa_base == "banco-ausente":
        return construir_recusa_argumento_ausente(verbo_desf, ato_desf, "<banco>", onde=onde)
    if causa_base == "sql-ausente":
        return construir_recusa_argumento_ausente(
            verbo_desf, ato_desf, "--sql", formato='"SELECT ..."', onde=onde
        )
    if causa_base == "lista-invalida":
        return construir_recusa_valor_fora_da_lista(
            verbo_desf, ato_desf, "<tipo>", alvo, ("bases", "resultados", "execucoes"), onde=onde
        )
    if causa_base in {"objeto-ausente", "receita-ausente", "execucao-ausente"}:
        nome_arg = {
            "objeto-ausente": "<id>",
            "receita-ausente": "<receita>",
            "execucao-ausente": "<execucao_id>",
        }[causa_base]
        return construir_recusa_argumento_ausente(verbo_desf, ato_desf, nome_arg, onde=onde)
    return None


def _recusar_falha_desfechante(
    verbo_desf: str,
    ato: str | None,
    args_ns: argparse.Namespace | None,
    exc: Falha,
) -> int:
    from cliente_io.recusa import Recusa, escrever

    ato_desf = _ato_desfechante(ato, args_ns)
    causa_base, _, detalhe = exc.causa.partition(":")
    alvo = getattr(args_ns, "alvo", None) or ""
    onde = f"{verbo_desf} {ato_desf}"
    rec_analise = _recusa_origem_analise(causa_base, detalhe, onde, exc.correcao)
    rec = (
        rec_analise
        or _recusa_museu(causa_base, detalhe, onde, exc.correcao)
        or _recusa_consulta_analise(causa_base, detalhe, onde, exc.correcao)
        or _recusa_uso_analise(verbo_desf, ato_desf, causa_base, alvo, onde)
    )
    if rec is not None:
        return escrever(rec, verbo=verbo_desf, ato=ato_desf)
    if causa_base in {"banco-indisponivel", "leitura-sem-role", "docker-ausente", "registro-ausente", "receita-ausente-na-release"}:
        rec = Recusa(saida=3, codigo="dependencia-indisponivel", onde=onde, recebido=detalhe or causa_base)
    elif causa_base in {"consulta-recusada", "identidade-ausente", "acesso-negado"}:
        rec = Recusa(saida=4, codigo="acesso-negado", onde=onde, recebido=detalhe or causa_base)
    elif causa_base in {"consulta-excedeu-teto", "consulta-incompleta"}:
        rec = Recusa(saida=5, codigo="indeterminavel", onde=onde, recebido=detalhe)
    elif causa_base in {"objeto-nao-encontrado", "execucao-nao-encontrada", "base-nao-encontrada"}:
        chave = detalhe or alvo
        rec = Recusa(saida=1, codigo="chave-inexistente", onde=onde, recebido=chave, fatos={"chave": chave} if chave else {})
    else:
        codigo = {
            1: "chave-inexistente",
            2: "forma-invalida",
            3: "dependencia-indisponivel",
            4: "acesso-negado",
        }.get(exc.exit, "indeterminavel")
        rec = Recusa(saida=exc.exit, codigo=codigo, onde=onde, recebido=detalhe or causa_base)
    return escrever(rec, verbo=verbo_desf, ato=ato_desf)


def main(argv: list[str] | None = None) -> int:
    import sys

    from ajuda.servir import (
        DetalheRecusaUso,
        atender_ajuda_se_pedida,
        construir_recusa_argumento_excedente,
        recusar_ato,
        recusar_flag,
        recusar_uso,
    )
    from cliente_io.recusa import escrever

    verbo_desf = (os.environ.get("PF_VERBO_ORIGEM") or "").strip() or "analise"
    bruto = list(sys.argv[1:] if argv is None else argv)
    rc_ajuda = atender_ajuda_se_pedida("analise", bruto)
    if rc_ajuda is not None:
        return rc_ajuda
    ato = bruto[0] if bruto and not bruto[0].startswith("-") else None
    bloco = {}
    try:
        a = parser().parse_args(bruto)
        ato = a.ato
        if not a.guia and (not ato or ato not in _ATOS_ANALISE):
            return recusar_ato(verbo_desf, ato or "")
    except _ErroFlagParser as exc_flag:
        if not ato or ato not in _ATOS_ANALISE:
            return recusar_ato(verbo_desf, ato or "")
        return recusar_flag(verbo_desf, ato, exc_flag.flag)
    except _ErroArgumentoExcedente as exc_exc:
        ato_ref = ato if (ato and ato in _ATOS_ANALISE) else "consultar"
        return escrever(
            construir_recusa_argumento_excedente(verbo_desf, ato_ref, exc_exc.excedente),
            verbo=verbo_desf,
            ato=ato_ref,
        )
    except _ErroSintaxeParser as exc_sint:
        ato_ref = ato if (ato and ato in _ATOS_ANALISE) else "consultar"
        return recusar_uso(
            verbo_desf,
            ato_ref,
            DetalheRecusaUso(
                codigo=exc_sint.codigo,
                recebido=" ".join(bruto),
                fatos={"argumento": "<valor>"} if exc_sint.codigo == "argumento-ausente" else {},
            ),
        )
    try:
        if a.guia:
            exigir(a.guia == "preparacao", "guia-desconhecido")
            from .guia import ler

            print(ler(), end="")
            return 0
        motor = runtime()
        if ato == "bancos":
            from .bancos import listar as listar_bancos

            rc, bloco = listar_bancos(a.alvo)
        elif ato == "museu":
            from .museu import executar as executar_museu

            rc, bloco = executar_museu(a.alvo, a.destino)
        elif ato == "consultar":
            from .consulta import TETO_LINHAS_PADRAO, consultar as consultar_sql

            exigir(a.alvo, "banco-ausente")
            sql_texto = a.sql or a.destino
            if sql_texto is None and not sys.stdin.isatty():
                sql_texto = sys.stdin.read()
            exigir(
                bool(sql_texto and sql_texto.strip()),
                "sql-ausente",
                2,
                (
                    f"Falta a consulta SQL em {verbo_desf} consultar {a.alvo}. "
                    f"Use {verbo_desf} consultar apenas na exploração escavar e passe a consulta após o nome do banco "
                    f'ou com --sql: {verbo_desf} consultar {a.alvo} --sql "SELECT ...". '
                    f"Para inspecionar as vistas do banco, use {verbo_desf} ler banco {a.alvo}."
                ),
            )
            rc, bloco = consultar_sql(
                a.alvo,
                sql_texto,
                limite=a.limite if a.limite is not None else TETO_LINHAS_PADRAO,
            )
        elif ato == "carregar":
            from .pouso import carregar as carregar_pouso, normalizar_tabela

            exigir(a.alvo and a.arquivo, "tabela-ou-arquivo-ausente")
            normalizar_tabela(a.alvo)
            cat = motor.catalogo()
            try:
                bloco = carregar_pouso(
                    cat.conn,
                    motor.sujeito,
                    a.alvo,
                    Path(a.arquivo),
                    {"formato": a.formato, "corte": a.corte, "modo": a.modo},
                )
                rc = 0
            finally:
                cat.conn.close()
        elif ato in {"preparar", "montar"}:
            exigir(a.alvo, "receita-ausente")
            rc, bloco = motor.rodar(
                ato, a.alvo, base_id=a.base, corte=a.corte, params=a.param
            )
        elif ato == "refazer":
            exigir(a.alvo, "execucao-ausente")
            rc, bloco = motor.rodar("refazer", origem=a.alvo, reler=a.reler)
        elif ato == "travar":
            from raizes import bancada

            exigir(a.alvo and a.bancada, "bancada-ou-receita-ausente")
            nome_seguro(a.alvo)
            import re

            exigir(
                re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,80}", a.bancada), "bancada-invalida"
            )
            raiz_bancada = bancada() / "wt/platafirma-conhecimento"
            candidatos = list(raiz_bancada.glob(a.bancada))
            exigir(len(candidatos) == 1, "bancada-desconhecida")
            pasta = relativo(candidatos[0], "analise/" + a.alvo)
            exigir(pasta.is_dir(), "receita-ausente-na-bancada")
            sha = ambiente.travar(pasta, motor.cache)
            rc, bloco = (
                0,
                {
                    "estado": "pronta",
                    "causa": "lock-gravado",
                    "sha256": sha,
                    "caminho": str(pasta / "uv.lock"),
                },
            )
        else:
            cat = motor.catalogo()
            try:
                if ato == "listar":
                    tipo = a.alvo or "bases"
                    exigir(
                        tipo in {"bases", "resultados", "execucoes"}, "lista-invalida"
                    )
                    if a.receita:
                        nome_seguro(a.receita)
                    bloco = {"estado": "pronta", "itens": cat.listar(tipo, a.receita)}
                    rc = 0
                elif ato == "descartar":
                    exigir(a.alvo, "objeto-ausente")
                    cat.descartar(a.alvo)
                    bloco = {"estado": "descartada"}
                    rc = 0
                elif ato == "entregar":
                    exigir(a.alvo and a.destino, "objeto-ou-destino-ausente")
                    bloco = cat.entregar(
                        a.alvo, "*" if a.destino == "todos" else a.destino
                    )
                    rc = 0
                else:
                    bloco = _ler(motor, cat, ato, a)
                    rc = 0
            finally:
                cat.conn.close()
    except Falha as e:
        if verbo_desf in {"acervo", "dados"} or os.environ.get("PF_DESFECHO_ARQUIVO"):
            return _recusar_falha_desfechante(verbo_desf, ato, a, e)
        rc = e.exit
        bloco = {
            "estado": "recusada" if rc == 4 else "incompleta",
            "causa": e.causa,
            "correcao": e.correcao,
        }
    except Exception:
        if verbo_desf in {"acervo", "dados"} or os.environ.get("PF_DESFECHO_ARQUIVO"):
            from cliente_io.recusa import Recusa

            ato_desf = _ato_desfechante(ato, a)
            return escrever(
                Recusa(saida=5, codigo="indeterminavel", onde=f"{verbo_desf} {ato_desf}"),
                verbo=verbo_desf,
                ato=ato_desf,
            )
        rc = 5
        bloco = {
            "estado": "incompleta",
            "causa": "dependencia-ou-executor-indisponivel",
        }
    if (
        rc != 0
        and bloco.get("causa")
        and bloco.get("estado") not in {"pronta", "igual", "divergente", "reprovada"}
        and (verbo_desf in {"acervo", "dados"} or os.environ.get("PF_DESFECHO_ARQUIVO"))
    ):
        return _recusar_falha_desfechante(
            verbo_desf,
            ato,
            a,
            Falha(rc, str(bloco["causa"]), str(bloco.get("correcao") or "")),
        )
    retorno = dict.fromkeys(
        (
            "ato",
            "execucao_id",
            "base_id",
            "resultado_id",
            "estado",
            "exit",
            "causa",
            "correcao",
            "expires_at",
        )
    )
    retorno.update(bloco)
    retorno.update({"ato": ato, "exit": rc})
    print(json_canonico(retorno))
    if rc == 2 and ato in {"preparar", "montar"}:
        print("analise --guia preparacao")
    return rc
