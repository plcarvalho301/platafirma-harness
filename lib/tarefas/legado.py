"""Tradução das palavras e opções antigas do `tarefas` (arquivo 7).

Regras:
- Palavra antiga que LÊ: traduz para o ato novo, executa e devolve aviso da chamada nova.
- Palavra antiga que GRAVA: NÃO executa e sai em saída 2 com a chamada nova e `# stdin:` em `proximo`.
- Atos de balde retirados (`dt`, `achado`, `desvio`): saem em saída 2 apontando para `fila`.
"""
from __future__ import annotations

import json
import os
import shlex
from collections.abc import Sequence
from dataclasses import dataclass

from cliente_io.recusa import Recusa

ATOS_BALDE_RETIRADOS: frozenset[str] = frozenset({"dt", "achado", "desvio"})

ATOS_ANTIGOS_LEITURA: frozenset[str] = frozenset(
    {
        "ver",
        "comentarios",
        "listar-tudo",
        "espera-dono",
        "carteira",
        "modelo",
        "estados",
        "compromisso",
    }
)

ATOS_ANTIGOS_ESCRITA: frozenset[str] = frozenset(
    {
        "editar",
        "fechar",
        "pedir",
        "sub",
        "abrange",
        "converter",
        "inventario",
        "aceite",
    }
)

ATOS_ANTIGOS_DUAIS: frozenset[str] = frozenset({"insumo", "fluxo"})

TODOS_ATOS_ANTIGOS: frozenset[str] = (
    ATOS_ANTIGOS_LEITURA | ATOS_ANTIGOS_ESCRITA | ATOS_ANTIGOS_DUAIS
)

ESTADOS_FINAIS_CONHECIDOS: frozenset[str] = frozenset(
    {"entregue", "cancelada", "descartada", "resolvido"}
)

_TIPOS_CRIAR_NOVOS: frozenset[str] = frozenset(
    {"epico", "solucao", "feature", "story", "incidente", "ideia", "lote", "tarefa", "task", "insumo"}
)


@dataclass(frozen=True)
class TraducaoLeitura:
    """Resultado da tradução de uma chamada antiga de leitura para a forma nova."""

    ato: str
    args: tuple[str, ...]
    aviso: str


def _fmt_cmd(ato: str, args: Sequence[str]) -> str:
    partes = ["tarefas", ato, *(shlex.quote(a) for a in args)]
    return " ".join(partes)


def _proximo_com_stdin(comando: str, stdin_doc: str | None = None) -> str:
    if not stdin_doc:
        return comando
    return f"{comando}\n# stdin:\n{stdin_doc.rstrip()}"


def _montar_yaml_md(dados: dict[str, object], corpo: str = "") -> str:
    linhas: list[str] = []
    if dados:
        linhas.append("---")
        for k, v in dados.items():
            if isinstance(v, list):
                linhas.append(f"{k}: [{', '.join(str(x) for x in v)}]")
            elif v is None:
                linhas.append(f"{k}: null")
            else:
                linhas.append(f"{k}: {v}")
        linhas.append("---")
    if corpo.strip():
        linhas.append(corpo.strip())
    return "\n".join(linhas)


def _recusar_escrita_antiga(
    ato_antigo: str,
    *,
    cura: str,
    comando: str,
    stdin_doc: str | None = None,
    codigo: str = "ato-desconhecido",
) -> Recusa:
    return Recusa(
        2,
        codigo,
        onde=f"tarefas {ato_antigo}",
        recebido=ato_antigo,
        regra="verbo:tarefas#a-passagem-da-palavra-antiga",
        cura=cura,
        proximo=_proximo_com_stdin(comando, stdin_doc),
        fatos={"ato_antigo": ato_antigo, "comando_novo": comando},
    )


def _consumir_flags_simples(
    args: Sequence[str],
    com_valor: frozenset[str],
    sem_valor: frozenset[str],
) -> tuple[list[str], dict[str, list[str]], set[str]]:
    posicionais: list[str] = []
    valores: dict[str, list[str]] = {}
    bools: set[str] = set()
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in com_valor:
            val = args[i + 1] if i + 1 < len(args) else ""
            valores.setdefault(tok, []).append(val)
            i += 2
            continue
        if tok.startswith("--") and "=" in tok:
            chave, _, val = tok.partition("=")
            if chave in com_valor:
                valores.setdefault(chave, []).append(val)
                i += 1
                continue
        if tok in sem_valor:
            bools.add(tok)
            i += 1
            continue
        posicionais.append(tok)
        i += 1
    return posicionais, valores, bools


def _traduzir_args_listar_antigo(args: Sequence[str]) -> tuple[list[str], bool]:
    """Traduz opções antigas de `listar` / `listar-tudo` para o contrato novo."""
    novos: list[str] = []
    alterou = False
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--quadro":
            alterou = True
            novos.extend(["--visao", "quadro"])
            i += 2 if i + 1 < len(args) and not args[i + 1].startswith("--") else 1
            continue
        if tok.startswith("--quadro="):
            alterou = True
            novos.extend(["--visao", "quadro"])
            i += 1
            continue
        if tok == "--originacao" and i + 1 < len(args):
            alterou = True
            val = args[i + 1].strip().lower()
            if val == "incidente":
                novos.extend(["--fluxo", "restabelecer-producao"])
            i += 2
            continue
        if tok.startswith("--originacao="):
            alterou = True
            val = tok.split("=", 1)[1].strip().lower()
            if val == "incidente":
                novos.extend(["--fluxo", "restabelecer-producao"])
            i += 1
            continue
        if tok == "--ultimos" and i + 1 < len(args):
            alterou = True
            novos.extend(["--limite", args[i + 1]])
            i += 2
            continue
        if tok.startswith("--ultimos="):
            alterou = True
            novos.extend(["--limite", tok.split("=", 1)[1]])
            i += 1
            continue
        if tok == "--paradas":
            alterou = True
            i += 1
            continue
        if tok == "--dono" and i + 1 < len(args):
            alterou = True
            novos.extend(["--cadeira", args[i + 1]])
            i += 2
            continue
        if tok == "--tipo" and i + 1 < len(args):
            alterou = True
            novos.extend(["--nivel", args[i + 1]])
            i += 2
            continue
        novos.append(tok)
        i += 1
    return novos, alterou


def traduzir_chamada_antiga(
    ato: str, args: Sequence[str], stdin_texto: str = ""
) -> TraducaoLeitura | None:
    """Inspeciona `(ato, args)` por palavras ou formas antigas.

    - Retorna `TraducaoLeitura` se for leitura antiga (executar e avisar).
    - Levanta `Recusa(2, ...)` se for escrita antiga ou comando retirado (não executar).
    - Retorna `None` se for chamada nova normal.
    """
    if ato in ATOS_BALDE_RETIRADOS:
        raise Recusa(
            2,
            "ato-nao-aceito",
            onde=f"tarefas {ato}",
            recebido=ato,
            regra="verbo:tarefas#o-que-e",
            cura=f"O ato '{ato}' saiu de tarefas; use o verbo fila para operar os baldes de entrega pequena.",
            proximo="fila listar balde",
            fatos={"verbo": "tarefas", "ato": ato, "verbo_dono": "fila"},
        )

    # --- Leituras antigas (executam e avisam) -------------------------------

    if ato == "ver":
        cmd = _fmt_cmd("ler", args)
        return TraducaoLeitura("ler", tuple(args), f"aviso: 'ver' foi substituído; use: {cmd}")

    if ato == "comentarios":
        if not args:
            raise _recusar_escrita_antiga(
                "comentarios",
                cura="Use 'tarefas listar comentario --card <card>'.",
                comando="tarefas listar comentario --card <card>",
            )
        card = args[0]
        resto = list(args[1:])
        novos = ["comentario", "--card", card, *resto]
        cmd = _fmt_cmd("listar", novos)
        return TraducaoLeitura(
            "listar", tuple(novos), f"aviso: 'comentarios' foi substituído; use: {cmd}"
        )

    if ato == "listar-tudo":
        trad, _ = _traduzir_args_listar_antigo(args)
        cmd = _fmt_cmd("listar", trad)
        return TraducaoLeitura(
            "listar", tuple(trad), f"aviso: 'listar-tudo' foi substituído; use: {cmd}"
        )

    if ato == "espera-dono":
        novos = ["--visao", "espera-dono", *args]
        cmd = _fmt_cmd("listar", novos)
        return TraducaoLeitura(
            "listar", tuple(novos), f"aviso: 'espera-dono' foi substituído; use: {cmd}"
        )

    if ato == "carteira":
        pos, vals, bools = _consumir_flags_simples(
            args, frozenset({"--cadeira", "--limite", "--cursor"}), frozenset({"--json"})
        )
        cad = (vals.get("--cadeira") or [None])[-1] or (pos[0] if pos else "") or os.environ.get("PF_CADEIRA", "").strip()
        novos = []
        if cad:
            novos.extend(["--carteira", cad])
        for f in ("--limite", "--cursor"):
            if f in vals:
                novos.extend([f, vals[f][-1]])
        if "--json" in bools:
            novos.append("--json")
        cmd = _fmt_cmd("listar", novos)
        return TraducaoLeitura(
            "listar", tuple(novos), f"aviso: 'carteira' foi substituído; use: {cmd}"
        )

    if ato == "compromisso":
        novos = ["fluxo:entregar-valor", *(a for a in args if a == "--json")]
        cmd = _fmt_cmd("ler", novos)
        return TraducaoLeitura(
            "ler", tuple(novos), f"aviso: 'compromisso' foi substituído; use: {cmd}"
        )

    if ato == "modelo":
        pos, vals, bools = _consumir_flags_simples(args, frozenset({"--fluxo"}), frozenset({"--json"}))
        fluxo = (vals.get("--fluxo") or [None])[-1]
        if not fluxo:
            nivel = pos[0].lower() if pos else ""
            fluxo = "restabelecer-producao" if nivel == "incidente" else "entregar-valor"
        novos = [f"fluxo:{fluxo}"]
        if "--json" in bools:
            novos.append("--json")
        cmd = _fmt_cmd("ler", novos)
        return TraducaoLeitura(
            "ler", tuple(novos), f"aviso: 'modelo' foi substituído; use: {cmd}"
        )

    if ato == "estados":
        pos, _, bools = _consumir_flags_simples(args, frozenset(), frozenset({"--json"}))
        alvo = pos[0] if pos else ""
        if alvo and (alvo.lstrip("#").isdigit() or "." in alvo or alvo.startswith("card:")):
            novos = [alvo]
        else:
            fluxo = alvo if alvo and not alvo.startswith("-") else "entregar-valor"
            novos = [f"fluxo:{fluxo}"]
        if "--json" in bools:
            novos.append("--json")
        cmd = _fmt_cmd("ler", novos)
        return TraducaoLeitura(
            "ler", tuple(novos), f"aviso: 'estados' foi substituído; use: {cmd}"
        )

    if ato == "fluxo":
        if not args or args[0] == "listar":
            novos = ["fluxo", *(a for a in args[1:] if a == "--json")]
            cmd = _fmt_cmd("listar", novos)
            return TraducaoLeitura(
                "listar", tuple(novos), f"aviso: 'fluxo listar' foi substituído; use: {cmd}"
            )
        if args[0] == "ler" and len(args) >= 2:
            slug = args[1].removeprefix("fluxo:")
            novos = [f"fluxo:{slug}", *(a for a in args[2:] if a == "--json")]
            cmd = _fmt_cmd("ler", novos)
            return TraducaoLeitura(
                "ler", tuple(novos), f"aviso: 'fluxo ler' foi substituído; use: {cmd}"
            )
        if args[0] == "trocar":
            card = args[1] if len(args) >= 2 else "<card>"
            raise _recusar_escrita_antiga(
                "fluxo trocar",
                cura="A troca de fluxo saiu do rastreador. Para mudar o nível em proposto, use trocar; depois disso abra um card novo.",
                comando=f"tarefas trocar {card}",
                stdin_doc="---\nnivel: <nivel>\n---",
            )
        # `tarefas fluxo <card>` → lê o card (que traz fluxo e destinos) ou fluxo:<slug>
        alvo = args[0]
        if alvo.lstrip("#").isdigit() or "." in alvo or alvo.startswith("card:"):
            novos = [alvo, *(a for a in args[1:] if a == "--json")]
            cmd = _fmt_cmd("ler", novos)
            return TraducaoLeitura(
                "ler", tuple(novos), f"aviso: 'fluxo <card>' foi substituído; use: {cmd}"
            )
        novos = [f"fluxo:{alvo.removeprefix('fluxo:')}", *(a for a in args[1:] if a == "--json")]
        cmd = _fmt_cmd("ler", novos)
        return TraducaoLeitura(
            "ler", tuple(novos), f"aviso: 'fluxo' foi substituído; use: {cmd}"
        )

    if ato == "insumo":
        return _traduzir_insumo(args, stdin_texto)

    # --- Formas antigas em atos novos que LÊEM ------------------------------

    if ato == "listar":
        trad, alterou = _traduzir_args_listar_antigo(args)
        if alterou:
            cmd = _fmt_cmd("listar", trad)
            return TraducaoLeitura(
                "listar", tuple(trad), f"aviso: opções antigas em 'listar'; use: {cmd}"
            )
        return None

    if ato == "ler" and "--cabecalho" in args:
        novos = [
            a
            for a in args
            if a != "--cabecalho"
        ]
        if "--campos" not in novos:
            novos.extend(
                ["--campos", "chave,titulo,nivel,selos,estado,aberto,cadeira,executor,capacidades"]
            )
        cmd = _fmt_cmd("ler", novos)
        return TraducaoLeitura(
            "ler", tuple(novos), f"aviso: '--cabecalho' foi substituído; use: {cmd}"
        )

    if ato == "verificar" and len(args) >= 2 and args[0] == "card":
        novos = [args[1], *args[2:]]
        cmd = _fmt_cmd("verificar", novos)
        return TraducaoLeitura(
            "verificar", tuple(novos), f"aviso: 'verificar card <n>' foi substituído; use: {cmd}"
        )

    # --- Formas antigas em atos novos que GRAVAM (saída 2 sem executar) -----

    if ato == "mover" and len(args) >= 2:
        alvo = args[0]
        destino = args[1].strip().lower()
        if destino in ESTADOS_FINAIS_CONHECIDOS:
            _, vals, _ = _consumir_flags_simples(
                args[2:], frozenset({"--motivo"}), frozenset({"--cascata", "--encadear", "--json"})
            )
            motivo = (vals.get("--motivo") or [""])[-1] or stdin_texto.strip()
            raise _recusar_escrita_antiga(
                "mover",
                codigo="combinacao-invalida",
                cura=f"Estado final '{destino}' usa o ato 'encerrar', e não 'mover'.",
                comando=f"tarefas encerrar {alvo} {destino}",
                stdin_doc=motivo or None,
            )
        if "--motivo" in args[2:] or "--cascata" in args[2:] or "--encadear" in args[2:]:
            _, vals, _ = _consumir_flags_simples(
                args[2:], frozenset({"--motivo"}), frozenset({"--cascata", "--encadear", "--json"})
            )
            motivo = (vals.get("--motivo") or [""])[-1] or stdin_texto.strip()
            stdin_doc = (
                f"---\nmotivo: {motivo}\n---" if destino == "despriorizada" and motivo else (motivo or None)
            )
            raise _recusar_escrita_antiga(
                "mover",
                codigo="flag-desconhecida",
                cura="O motivo agora vai na entrada padrão, e --cascata/--encadear foram retirados.",
                comando=f"tarefas mover {alvo} {destino}",
                stdin_doc=stdin_doc,
            )

    if ato == "criar" and args:
        primeiro = args[0].strip().lower()
        if primeiro not in _TIPOS_CRIAR_NOVOS or any(
            a.startswith(("--nivel", "--desc", "--secao", "--cadeira", "--pai", "--capacidade", "--fluxo", "--executor", "--produto", "--incidente", "--originacao"))
            for a in args
        ):
            return _recusar_criar_antigo(args, stdin_texto)

    if ato == "ordenar" and any(a in ("--antes", "--depois") or a.startswith(("--antes=", "--depois=")) for a in args):
        pos, vals, _ = _consumir_flags_simples(
            args, frozenset({"--antes", "--depois"}), frozenset({"--json"})
        )
        card = pos[0] if pos else "<card>"
        if "--antes" in vals:
            cmd = f"tarefas ordenar {card} antes {vals['--antes'][-1]}"
        elif "--depois" in vals:
            cmd = f"tarefas ordenar {card} depois {vals['--depois'][-1]}"
        else:
            cmd = f"tarefas ordenar {card} antes <outro>"
        raise _recusar_escrita_antiga(
            "ordenar",
            codigo="flag-desconhecida",
            cura="Use a forma posicional 'tarefas ordenar <card> antes|depois <outro>'.",
            comando=cmd,
        )

    # --- Escritas antigas (saída 2 sem executar) ----------------------------

    if ato == "editar":
        return _recusar_editar_antigo(args, stdin_texto)

    if ato == "fechar":
        pos, vals, _ = _consumir_flags_simples(
            args, frozenset({"--motivo"}), frozenset({"--cascata", "--json"})
        )
        card = pos[0] if len(pos) >= 1 else "<card>"
        estado = pos[1] if len(pos) >= 2 else "entregue"
        motivo = (vals.get("--motivo") or [""])[-1] or stdin_texto.strip()
        raise _recusar_escrita_antiga(
            "fechar",
            cura="'fechar' foi substituído por 'encerrar'.",
            comando=f"tarefas encerrar {card} {estado}",
            stdin_doc=motivo or None,
        )

    if ato == "pedir":
        pos, vals, _ = _consumir_flags_simples(
            args,
            frozenset({"--nivel", "--fluxo", "--titulo", "--pai", "--cadeira", "--executor", "--capacidade", "--desc"}),
            frozenset({"--desc-stdin", "--json"}),
        )
        ideia = pos[0] if pos else "<ideia>"
        nivel = (vals.get("--nivel") or ["story"])[-1]
        dados: dict[str, object] = {"ideia": ideia}
        if "--titulo" in vals:
            dados["titulo"] = vals["--titulo"][-1]
        if "--pai" in vals:
            dados["pai"] = vals["--pai"][-1]
        if "--cadeira" in vals:
            dados["cadeira"] = vals["--cadeira"][-1]
        if "--executor" in vals:
            dados["executor"] = vals["--executor"][-1]
        if "--capacidade" in vals:
            dados["capacidades"] = vals["--capacidade"]
        corpo = (vals.get("--desc") or [""])[-1] or stdin_texto.strip()
        raise _recusar_escrita_antiga(
            "pedir",
            cura="'pedir' foi substituído por 'criar <nivel>' com 'ideia:' nos dados do documento.",
            comando=f"tarefas criar {nivel}",
            stdin_doc=_montar_yaml_md(dados, corpo),
        )

    if ato == "sub":
        pos, vals, _ = _consumir_flags_simples(
            args,
            frozenset({"--pai", "--titulo", "--desc"}),
            frozenset({"--sem-pai", "--json"}),
        )
        if "--sem-pai" in vals or (args and "--sem-pai" in args):
            card = pos[0] if pos else "<card>"
            raise _recusar_escrita_antiga(
                "sub",
                cura="Para remover o pai de um card, use 'trocar' com 'pai: null'.",
                comando=f"tarefas trocar {card}",
                stdin_doc="---\npai: null\n---",
            )
        if len(pos) >= 2:
            pai, filho = pos[0], pos[1]
            raise _recusar_escrita_antiga(
                "sub",
                cura="Para subordinar um card a um pai, use 'trocar' com o dado 'pai'. Para tarefa, use 'criar tarefa <card>'.",
                comando=f"tarefas trocar {filho}",
                stdin_doc=f"---\npai: {pai}\n---",
            )
        card = pos[0] if pos else "<card>"
        raise _recusar_escrita_antiga(
            "sub",
            cura="'sub' foi substituído por 'criar tarefa <card>' (e trocar/mover/encerrar sobre <card>.t<n>) ou 'trocar <filho>' com 'pai:'.",
            comando=f"tarefas criar tarefa {card}",
            stdin_doc="---\ntitulo: <título da tarefa>\n---",
        )

    if ato == "abrange":
        pos, vals, _ = _consumir_flags_simples(
            args,
            frozenset({"--componente", "--adicionar", "--retirar"}),
            frozenset({"--json"}),
        )
        story = pos[0] if pos else "<story>"
        comps = vals.get("--componente") or vals.get("--adicionar") or pos[1:] or ["componente:<slug>"]
        raise _recusar_escrita_antiga(
            "abrange",
            cura="'abrange' foi substituído pelo dado 'componentes' em 'trocar'.",
            comando=f"tarefas trocar {story}",
            stdin_doc=_montar_yaml_md({"componentes": comps}),
        )

    if ato in ("converter", "inventario", "aceite"):
        dicas = {
            "converter": "A conversão de incidente em story saiu do rastreador; encerre o incidente em descartada e crie a story.",
            "inventario": "O inventário saiu do rastreador; registre peças e regras nos Compromissos do card com 'tarefas trocar <card>.compromissos'.",
            "aceite": "O ato 'aceite' saiu do rastreador; registre o veredito na Avaliação com 'tarefas trocar <card>.avaliacao'.",
        }
        prox = {
            "converter": "tarefas criar story",
            "inventario": "tarefas trocar <card>.compromissos",
            "aceite": "tarefas trocar <card>.avaliacao",
        }
        raise _recusar_escrita_antiga(ato, cura=dicas[ato], comando=prox[ato])

    return None


def _traduzir_insumo(args: Sequence[str], stdin_texto: str) -> TraducaoLeitura:
    if not args:
        cmd = "tarefas listar insumo"
        return TraducaoLeitura("listar", ("insumo",), f"aviso: 'insumo' foi substituído; use: {cmd}")
    sub = args[0].strip().lower()
    resto = args[1:]

    if sub == "listar":
        novos = ["insumo"]
        i = 0
        while i < len(resto):
            tok = resto[i]
            if tok == "--abertos":
                i += 1
                continue
            if tok == "--por-pagina" and i + 1 < len(resto):
                novos.extend(["--limite", resto[i + 1]])
                i += 2
                continue
            if tok == "--pagina" and i + 1 < len(resto):
                i += 2
                continue
            if not tok.startswith("--") and "--card" not in novos:
                novos.extend(["--card", tok])
                i += 1
                continue
            novos.append(tok)
            i += 1
        cmd = _fmt_cmd("listar", novos)
        return TraducaoLeitura(
            "listar", tuple(novos), f"aviso: 'insumo listar' foi substituído; use: {cmd}"
        )

    if sub == "ler":
        pos, _, bools = _consumir_flags_simples(resto, frozenset(), frozenset({"--json"}))
        iid = pos[1] if len(pos) >= 2 else (pos[0] if pos else "")
        iid = iid.removeprefix("insumo:")
        novos = [f"insumo:{iid}"] if iid else []
        if "--json" in bools:
            novos.append("--json")
        cmd = _fmt_cmd("ler", novos)
        return TraducaoLeitura(
            "ler", tuple(novos), f"aviso: 'insumo ler' foi substituído; use: {cmd}"
        )

    if sub == "criar":
        pos, vals, _ = _consumir_flags_simples(
            resto,
            frozenset({"--titulo", "--vira", "--alvo", "--posicao", "--com-quem-esta", "--gera", "--texto"}),
            frozenset({"--stdin", "--json"}),
        )
        card = pos[0] if pos else "<card>"
        dados: dict[str, object] = {}
        if "--titulo" in vals:
            dados["titulo"] = vals["--titulo"][-1]
        elif len(pos) >= 2:
            dados["titulo"] = pos[1]
        if "--vira" in vals:
            dados["vira"] = vals["--vira"][-1]
        if "--alvo" in vals:
            dados["alvos"] = vals["--alvo"]
        if "--posicao" in vals:
            dados["posicao"] = vals["--posicao"][-1]
        if "--com-quem-esta" in vals:
            dados["com_quem_esta"] = vals["--com-quem-esta"][-1]
        if "--gera" in vals:
            dados["gera"] = vals["--gera"]
        corpo = (vals.get("--texto") or [""])[-1] or stdin_texto.strip()
        raise _recusar_escrita_antiga(
            "insumo criar",
            cura="'insumo criar' foi substituído por 'criar insumo <card>'.",
            comando=f"tarefas criar insumo {card}",
            stdin_doc=_montar_yaml_md(dados, corpo),
        )

    if sub == "editar":
        pos, vals, bools = _consumir_flags_simples(
            resto,
            frozenset({"--titulo", "--vira", "--alvo", "--posicao", "--com-quem-esta", "--gera", "--destino", "--texto", "--antes", "--depois"}),
            frozenset({"--trecho", "--stdin", "--json"}),
        )
        iid = pos[1] if len(pos) >= 2 else (pos[0] if pos else "<n>")
        iid = iid.removeprefix("insumo:")
        if "--trecho" in bools or "--antes" in vals:
            doc_t = json.dumps(
                {"antes": (vals.get("--antes") or [""])[-1], "depois": (vals.get("--depois") or [""])[-1]},
                ensure_ascii=False,
            )
            raise _recusar_escrita_antiga(
                "insumo editar",
                cura="'insumo editar --trecho' foi substituído por 'trocar insumo:<n> --formato trecho'.",
                comando=f"tarefas trocar insumo:{iid} --formato trecho",
                stdin_doc=doc_t,
            )
        dados = {}
        for f, k in (("--titulo", "titulo"), ("--vira", "vira"), ("--posicao", "posicao"), ("--com-quem-esta", "com_quem_esta")):
            if f in vals:
                dados[k] = vals[f][-1]
        if "--alvo" in vals:
            dados["alvos"] = vals["--alvo"]
        if "--gera" in vals:
            dados["gera"] = vals["--gera"]
        if "--destino" in vals:
            dados["destinos"] = vals["--destino"]
        corpo = (vals.get("--texto") or [""])[-1] or stdin_texto.strip()
        raise _recusar_escrita_antiga(
            "insumo editar",
            cura="'insumo editar' foi substituído por 'trocar insumo:<n>'.",
            comando=f"tarefas trocar insumo:{iid}",
            stdin_doc=_montar_yaml_md(dados, corpo),
        )

    if sub == "integrar":
        pos, vals, _ = _consumir_flags_simples(
            resto, frozenset({"--destino", "--em"}), frozenset({"--json"})
        )
        iid = pos[1] if len(pos) >= 2 else (pos[0] if pos else "<n>")
        iid = iid.removeprefix("insumo:")
        destinos = vals.get("--destino") or vals.get("--em") or ([stdin_texto.strip()] if stdin_texto.strip() else ["<classe>:<slug>"])
        raise _recusar_escrita_antiga(
            "insumo integrar",
            cura="'insumo integrar' foi substituído por 'encerrar insumo:<n> integrado'.",
            comando=f"tarefas encerrar insumo:{iid} integrado",
            stdin_doc="\n".join(destinos),
        )

    if sub == "descartar":
        pos, vals, _ = _consumir_flags_simples(
            resto, frozenset({"--motivo"}), frozenset({"--json"})
        )
        iid = pos[1] if len(pos) >= 2 else (pos[0] if pos else "<n>")
        iid = iid.removeprefix("insumo:")
        motivo = (vals.get("--motivo") or [""])[-1] or stdin_texto.strip() or "<motivo>"
        raise _recusar_escrita_antiga(
            "insumo descartar",
            cura="'insumo descartar' foi substituído por 'encerrar insumo:<n> descartado'.",
            comando=f"tarefas encerrar insumo:{iid} descartado",
            stdin_doc=motivo,
        )

    if sub == "apagar":
        pos, _, _ = _consumir_flags_simples(resto, frozenset(), frozenset({"--json"}))
        iid = pos[1] if len(pos) >= 2 else (pos[0] if pos else "<n>")
        iid = iid.removeprefix("insumo:")
        raise _recusar_escrita_antiga(
            "insumo apagar",
            cura="'insumo apagar' foi substituído por 'apagar insumo:<n>'.",
            comando=f"tarefas apagar insumo:{iid}",
        )

    # `tarefas insumo <card> [--estado ...]` → leitura dos insumos do card
    novos = ["insumo", "--card", args[0], *args[1:]]
    cmd = _fmt_cmd("listar", novos)
    return TraducaoLeitura(
        "listar", tuple(novos), f"aviso: 'insumo <card>' foi substituído; use: {cmd}"
    )


def _recusar_criar_antigo(args: Sequence[str], stdin_texto: str) -> TraducaoLeitura:
    pos, vals, bools = _consumir_flags_simples(
        args,
        frozenset(
            {
                "--nivel",
                "--fluxo",
                "--cadeira",
                "--pai",
                "--executor",
                "--capacidade",
                "--produto",
                "--desc",
                "--secao",
                "--alvo",
                "--originacao",
                "--complexidade",
                "--estado",
                "--registro",
            }
        ),
        frozenset({"--incidente", "--desc-stdin", "--json"}),
    )
    if "--incidente" in bools:
        tipo = "incidente"
    else:
        nv = (vals.get("--nivel") or ["story"])[-1].strip().lower()
        nv = nv.replace("é", "e").replace("ç", "c").replace("ã", "a")
        tipo = nv if nv in _TIPOS_CRIAR_NOVOS else "story"

    if tipo in ("tarefa", "task"):
        card = (vals.get("--pai") or ["<card>"])[-1]
        dados: dict[str, object] = {}
        if pos:
            dados["titulo"] = pos[0]
        corpo = (vals.get("--desc") or [""])[-1] or stdin_texto.strip()
        raise _recusar_escrita_antiga(
            "criar",
            codigo="flag-desconhecida",
            cura="'criar' agora recebe o tipo na linha e os dados no documento em stdin.",
            comando=f"tarefas criar tarefa {card}",
            stdin_doc=_montar_yaml_md(dados, corpo),
        )

    dados = {}
    if pos and pos[0].lower() not in _TIPOS_CRIAR_NOVOS:
        dados["titulo"] = pos[0]
    if "--pai" in vals:
        dados["pai"] = vals["--pai"][-1]
    if "--cadeira" in vals:
        dados["cadeira"] = vals["--cadeira"][-1]
    if "--executor" in vals:
        dados["executor"] = vals["--executor"][-1]
    if "--capacidade" in vals:
        dados["capacidades"] = vals["--capacidade"]
    if "--produto" in vals:
        dados["produto"] = vals["--produto"][-1]
    if "--alvo" in vals:
        dados["alvo"] = vals["--alvo"][-1]

    partes_corpo: list[str] = []
    if "--secao" in vals:
        for s in vals["--secao"]:
            chave, _, txt = s.partition("=")
            if chave.strip():
                partes_corpo.append(f"## {chave.strip()}\n\n{txt.strip()}")
    desc = (vals.get("--desc") or [""])[-1] or stdin_texto.strip()
    if desc:
        partes_corpo.append(desc)

    raise _recusar_escrita_antiga(
        "criar",
        codigo="flag-desconhecida",
        cura="'criar' agora recebe a palavra do que nasce na linha e o documento na entrada padrão.",
        comando=f"tarefas criar {tipo}",
        stdin_doc=_montar_yaml_md(dados, "\n\n".join(partes_corpo)),
    )


def _recusar_editar_antigo(args: Sequence[str], stdin_texto: str) -> TraducaoLeitura:
    pos, vals, bools = _consumir_flags_simples(
        args,
        frozenset(
            {
                "--titulo",
                "--nivel",
                "--pai",
                "--cadeira",
                "--executor",
                "--capacidade",
                "--componente",
                "--produto",
                "--alvo",
                "--secao",
                "--desc",
                "--antes",
                "--depois",
            }
        ),
        frozenset({"--trecho", "--desc-stdin", "--json"}),
    )
    card = pos[0] if pos else "<card>"
    secao = (vals.get("--secao") or [None])[-1]
    alvo = f"{card}.{secao}" if secao else card

    if "--trecho" in bools or "--antes" in vals:
        doc_t = json.dumps(
            {"antes": (vals.get("--antes") or [""])[-1], "depois": (vals.get("--depois") or [""])[-1]},
            ensure_ascii=False,
        )
        raise _recusar_escrita_antiga(
            "editar",
            cura="'editar --trecho' foi substituído por 'trocar --formato trecho' com JSON na entrada padrão.",
            comando=f"tarefas trocar {alvo} --formato trecho",
            stdin_doc=doc_t,
        )

    if secao:
        corpo = (vals.get("--desc") or [""])[-1] or stdin_texto.strip()
        raise _recusar_escrita_antiga(
            "editar",
            cura="'editar --secao' foi substituído por 'trocar <card>.<campo>' com o texto na entrada padrão.",
            comando=f"tarefas trocar {alvo}",
            stdin_doc=corpo or "<texto do campo>",
        )

    dados: dict[str, object] = {}
    for f, k in (
        ("--titulo", "titulo"),
        ("--nivel", "nivel"),
        ("--pai", "pai"),
        ("--cadeira", "cadeira"),
        ("--executor", "executor"),
        ("--produto", "produto"),
        ("--alvo", "alvo"),
    ):
        if f in vals:
            dados[k] = vals[f][-1]
    if "--capacidade" in vals:
        dados["capacidades"] = vals["--capacidade"]
    if "--componente" in vals:
        dados["componentes"] = vals["--componente"]
    corpo = (vals.get("--desc") or [""])[-1] or stdin_texto.strip()

    raise _recusar_escrita_antiga(
        "editar",
        cura="'editar' foi substituído por 'trocar' com o documento na entrada padrão.",
        comando=f"tarefas trocar {card}",
        stdin_doc=_montar_yaml_md(dados, corpo),
    )
