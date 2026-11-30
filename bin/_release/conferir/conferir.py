#!/usr/bin/env python3
# conferir — compara o que esta DECLARADO com o que esta SERVIDO, por classe de alvo.
# capacidade: operacao
# dono: ti
# use para: declarado × servido, 'existe X?' (âncora de NEGATIVA), cabeçalho de verbo, paridade de serviço
# atos: existe, repo, commit, arranque, verbo, servico, skill, procedencia, superficie, front, ferramental, pdp, alcance, vocabulario, diagrama, card, jobs, unit, acervo, dependencias, sessao-orfa, copia, ontologia, escritor
# forma: relatorio
# cauda: sim
# componente: componente:verbo-conferir
"""Classes:

  servico [nome]   container gerido por compose: de onde sobe, SHA e sujeira do ref,
                   paridade entre o `environment` declarado e o ambiente do processo,
                   e o filtro de e-mail dos gates oauth2-proxy: `--email-domain=*` junto
                   da lista, ou gate sem filtro, e divergente (#3476).
  verbo   [nome]   cada verbo do PATH da plataforma: origem (symlink de repo, copia, so
                   no host, divergente), cabecalho (proposito, capacidade e dono), a
                   capacidade conferida contra o mapa vigente (vocabulario
                   arquitetura-negocio-operacao, como o acervo o serve), e a conta de
                   um verbo por capacidade. `cabecalho` responde, com aviso.
  skill   [nome]   skill servida no claude.ai: o blob que o carimbo do arquivo montado
                   declara, contra o blob da fonte no harness. O servido vive do outro
                   lado da fronteira — a sessao le o carimbo e passa em --servido.
  procedencia [nome]
                   caminho de execucao alcancavel por ~/AI/bin: resolve para dentro do
                   harness, ou consta como excecao em docs/procedencia-do-harness.md,
                   com dono e motivo. Nao julga cabecalho nem capacidade — so onde o
                   arquivo executado mora.
  repo    [nome]   clone de trabalho em ~/AI: o que esta rastreado contra a regua de
                   conformidade de repo. Com `--staged`, julga so o que o commit em curso
                   acrescenta, no repo do diretorio corrente — e o que o pre-commit
                   chama, para que gate e conferencia leiam a mesma regua.
                   materia de acervo, estado extraivel, blob que nao e fonte
                   editada a mao, render sem fonte irma e diretorio de topo nao
                   declarado no README.
  superficie [--staged]
                   equalizacao das superficies. Mede o PRODUTOR do `.mcp.json` de
                   cada uma — quem escreve o arquivo —, nunca os cwd vivos: cwd e
                   efemero, e o `.mcp.json` e rastreado no repo, entao ler os
                   wt-*/ e fitas/*/ era ler N copias do mesmo arquivo. Cada
                   superficie declara `produtor` em superficies.json: `codigo`
                   (dict no fonte, lido por AST) ou `arquivo-rastreado` (um
                   .mcp.json rastreado no repo; o produtor e o git). Verificavel
                   SEM produtor declarado reprova (hoje nenhuma e verificavel do
                   host: fabrica e fita sairam). Superficie sem
                   instancia viva nao e conector faltando. Julga tambem capacidade
                   sem meio e texto de cadeira citando tool fora de todo conector.
  front   [nome]   conformidade de deploy de front:
                   (1) tela de aplicacao (index.html+Dockerfile)
                   FORA de `platafirma-ui`; (2) artefato de front que monte segredo
                   de outra camada (env_file/environment/volume de segredo no compose
                   da tela) OU sirva rota de API (`proxy_pass` no nginx da tela). Nao
                   e a classe `superficie`, que mede produtor de `.mcp.json`.
  arranque [nome]  texto de arranque em cwd (`CLAUDE.md` sob ~/AI): e PONTEIRO para
                   `abertura/arranque.md`, ou copia com bloco proprio? Reprova so a
                   copia; nao julga a redacao do arranque, que e da dona do texto.
                   Com `--staged`, julga so o CLAUDE.md do commit em curso.
  ferramental [--json]
                   manifesto registro/porta.yaml contra o host: verbos em bin/
                   declarados no registro da porta resolvem no harness ou em
                   ~/AI/bin. So olha.
  commit  <arquivo> mensagem de commit em curso: os ids que ela CITA, contra o
                   rastreador. Recusa id inexistente e id de item fechado — os dois
                   predicados da F9 do rastreador, §5.1, e so eles. Ausencia de id
                   NAO recusa. E o que o hook `commit-msg` chama, com o caminho que o
                   git lhe passa em $1 (use `-` para ler de stdin).
                   Opt-in POR REPO: so julga onde houver `.conferir-commit` na raiz.
                   Sem o arquivo, sai 0 sem dizer nada — `core.hooksPath` e um
                   diretorio compartilhado por 20 clones, e hook novo la dentro liga
                   em todos ao mesmo tempo. Rollout e ato declarado, nao efeito colateral.
  existe  <tipo> <nome>
                   fato de existencia com ancora colavel — o produtor da linha
                   `NEGATIVA:` da conduta do dono (mesa ia #8, 26/08/2026).
                   Tipos: cadeira (Olaria, classe persona), chapeu (Olaria, classe
                   chapeu), verbo (~/AI/bin), card (rastreador, via `tarefas ler`),
                   arquivo (sob ~/AI; com `git log -1` quando rastreado), mesa
                   (item #N da cadeira corrente, via `mesa ver`) e entidade (Olaria
                   `/listar shape`). A PRIMEIRA linha da saida E a
                   ancora: `existe:`/`nao-existe:` + evidencia. Sai 0 (existe),
                   1 (nao existe), 2 (indeterminavel — fonte fora do ar ou uso
                   errado; nunca colapsa em 1: ausencia de resposta nao e
                   evidencia de ausencia, e `indeterminavel` NAO ancora negativa).

  jobs    [timer]  cada timer do systemd --user da conta: declarado (harness/instalar,
                   core/units-da-instancia.json, unit de automação com ficha ativa ou pacote do
                   sistema), link pelo atalho
                   estavel da release, nada da bancada, EnvironmentFile do porta
                   quando chama verbo, habilitado, ultima execucao sem falha; e o
                   timer que um instalador promete e nao esta agendado.

  acervo           predicados de conformidade sobre o catalogo e o motor
                   servidos (bin/_release/conferir/predicados_acervo.py): o 7
                   (fidelidade, sem bloqueante de classe A em papel de corpo) e o 9
                   (veredito da regua vigente), a pendencia do motor de §4.2 item 6,
                   dirigida a ia, que nao pesa no exit, e os invariantes I1 a I13 do guia
                   ciclo-de-vida-do-dado-do-acervo §6 (uma funcao cada; contagem e obras
                   de cada um no relato, `--json` traz `invariantes`). Sem retrato
                   guardado o exit segue nos predicados de hoje; com retrato
                   (`acervo listar biblioteca obra --situacao --retrato --guardar`) o
                   gate compara o de agora com o ultimo guardado: sai 1 so com violacao
                   bloqueante NOVA (e lista as obras que pioraram), a herdada vai ao
                   relato e nao trava. Catalogo ou motor fora: sai 5.

   vocabulario [alvo]
                    varre `<verbo> <ato>` entre crases em dono.md, oficio.md,
                    skills/*/SKILL.md e docs/spec_*.md e confere contra os atos
                    listados por bin/<verbo>; ato inexistente sai como "fora".

  sessao-orfa [tabela]
                   conta, por tabela, os sessao_id gravados sem sessao correspondente
                   no acervo e na fita contra a linha de base. Sai 0 sem
                   orfao novo, 1 com orfao novo, 5 se um banco nao responder.

  copia [balde|banco|indice]
                   toda materializacao viva tem declaracao de copia (
                   #3763): fonte, chave, atributos copiados, ato que repoe, modo (materializada
                   ou sob-demanda) e a linha de reprodutibilidade, com metodo e insumos (
                   D4). A declaracao mora no schema, por COMMENT `copia-de:` na tabela. Tres
                   substratos: banco (schema acervo do rag), indice (schema motor) e balde (os
                   espelhos de leitura; declarado e o que uma impressao reclama). A primeira
                   linha traz o total, as declaradas, as nao declaradas e as familias sem
                   coletor. Sai 0 com tudo declarado, 1 com materializacao sem declaracao ou
                   declaracao com defeito, 5 se um substrato nao responder. Nao expurga nada.

Classes conhecidas e ainda sem implementacao sao listadas como tais: ausencia se
declara, nunca se omite.

Sai 0 quando nao ha divergencia, 1 quando ha, 2 quando a chamada esta errada.
Nao muda nada: so olha.
"""
import datetime
import glob
import hashlib
import json
import re
import os
import shlex
import subprocess
import sys
import urllib.error
import urllib.request

# resultado.py mora ao lado deste arquivo; import por path, nao por sys.path do
# processo-pai (este script tanto roda direto quanto carregado por
# SourceFileLoader nos testes, e os dois precisam achar o modulo irmao).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resultado

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "lib"))
import raizes  # noqa: E402
import topologia  # noqa: E402
import units  # noqa: E402

# Predicados extraídos para bin/_lint
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import _lint.superficie as _sup  # noqa: E402
from _lint.superficie import _tools_citadas  # noqa: E402


# Costura: o predicado mora em bin/_lint; aqui ele mede o HARNESS desta conferencia.
# Sem ela o default do modulo e a arvore do PROPRIO codigo (a release), e `--staged`
# leria o indice errado e passaria calado. HARNESS e lido na chamada, nao no import.
def _conectores_do_produtor(prod):
    return _sup._conectores_do_produtor(prod, HARNESS)


def _texto_da_fita():
    return _sup._texto_da_fita(HARNESS)


def _quebradas_no_staged(padrao, servidas):
    return _sup._quebradas_no_staged(padrao, servidas, HARNESS)


def _raiz_bancada():
    """RAIZ e a bancada declarada da conta; PF_AI_DIR e override explicito e sai
    declarado no stderr. RAIZ alimenta toda classe deste arquivo
    -- por isso a resolucao nunca pode estourar: bancada indeclarada degrada pra ~/AI
    em vez de derrubar o processo pra quem so queria medir verbo ou servico."""
    valor = os.environ.get("PF_AI_DIR")
    if valor:
        print(f"conferir: RAIZ={valor} (override PF_AI_DIR)", file=sys.stderr)
        return valor
    try:
        raiz = str(raizes.bancada())
    except raizes.BancadaNaoDeclarada:
        raiz = os.path.expanduser("~/AI")
        print(f"conferir: RAIZ={raiz} (bancada nao declarada, default ~/AI)", file=sys.stderr)
        return raiz
    print(f"conferir: RAIZ={raiz} (raizes.bancada())", file=sys.stderr)
    return raiz


RAIZ = _raiz_bancada()
DEPLOY = os.environ.get("PF_DEPLOY_DIR", os.path.join(RAIZ, "deploy"))
BIN = os.environ.get("PF_BIN_DIR", os.path.join(RAIZ, "bin"))
HARNESS = os.environ.get("PF_HARNESS_DIR", os.path.join(RAIZ, "platafirma-harness"))
# Verbos irmaos (acervo, release, tarefas, mesa) saem so do bin da release no ar, como
# o BIN_DIR do proprio bin/release: a bancada nao tem bin/. Chamar por
# RAIZ/bin fazia o gate de `release promover` sair 127 no acervo e reprovar (#3142).
BIN_IRMAOS = os.path.join(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"),
                          "harness", "bin")
POLITICA_DIR = os.environ.get("PDP_DIR",
    os.path.join(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"), "core", "acesso"))
SUPERFICIES = os.path.join(POLITICA_DIR, "superficies.yaml")


def _sha_release():
    """sha curto do que HARNESS tem no HEAD — vai na ancora de `release conferir <classe>`
    HARNESS e o checkout destacado da release; fora desse
    contexto (bancada, teste) pode nao ser git ou nao ter HEAD, e a ancora degrada pra
    'desconhecido' em vez de estourar."""
    rc, out, _ = sh(["git", "-C", HARNESS, "rev-parse", "--short", "HEAD"])
    return out.strip() if rc == 0 and out.strip() else "desconhecido"

CLASSES_IMPLEMENTADAS = (
    "existe",
    "repo",
    "commit",
    "arranque",
    "verbo",
    "servico",
    "skill",
    "procedencia",
    "superficie",
    "front",
    "ferramental",
    "pdp",
    "alcance",
    "vocabulario",
    "diagrama",
    "card",
    "jobs",
    "unit",
    "acervo",
    "dependencias",
    "sessao-orfa",
    "copia",
    "ontologia",
    "escritor",
)

CLASSES_ABERTAS = {
    "canal": "regua do design system e de produto e ainda nao existe",
    "casco": "avaliacao CIS ja tem verbo proprio (oscap-casco), de seguranca",
}


def uso(erro=None, *, exit_code=2):
    if erro:
        print(f"erro: {erro}\n", file=sys.stderr)
    print(__doc__.strip(), file=sys.stderr)
    print("\nuso: conferir <classe> [alvo]", file=sys.stderr)
    print("     classes implementadas : " + " . ".join(CLASSES_IMPLEMENTADAS), file=sys.stderr)
    for c, motivo in CLASSES_ABERTAS.items():
        print(f"     classe declarada, sem implementacao : {c} — {motivo}", file=sys.stderr)
    sys.exit(exit_code)


def sh(args, cwd=None, env=None):
    # cwd inexistente faz subprocess.run levantar FileNotFoundError ANTES de rodar o
    # comando (o erro e do fork ao trocar de diretorio, nao do binario). Acontece quando
    # um container segue de pe apontando um working_dir (worktree de deploy) que ja foi
    # removido do disco: conferir_servico chamava sh(cwd=working_dir) e a conferencia
    # inteira caia num traceback em vez de reportar a deriva. Aqui vira returncode de
    # erro com motivo declarado, e o chamador segue medindo o resto.
    if cwd is not None and not os.path.isdir(cwd):
        return 127, "", f"diretorio de trabalho nao existe: {cwd}"
    try:
        p = subprocess.run(args, capture_output=True, text=True, cwd=cwd, env=env)
    except (FileNotFoundError, NotADirectoryError, PermissionError) as e:
        return 127, "", f"nao consegui executar em {cwd or os.getcwd()!r}: {e}"
    return p.returncode, p.stdout.strip(), p.stderr.strip()


# --- classe: servico --------------------------------------------------------

def containers(filtro=None):
    """Containers de compose. `filtro` casa o nome do container, o projeto do compose
    (o nome da stack no registro: `harness-controle`), o servico compose, o slug da stack
    (projeção de stacks) ou a familia da release (curta ou completa, ex: core, platafirma-core).
    Card #3150 e DT #275."""
    _, out, _ = sh(["docker", "ps", "--format", "{{.Names}}"])
    for nome in out.splitlines():
        _, j, _ = sh(["docker", "inspect", nome])
        try:
            d = json.loads(j)[0]
        except Exception:
            continue
        lab = d["Config"].get("Labels") or {}
        projeto = lab.get("com.docker.compose.project", "")
        wd = lab.get("com.docker.compose.project.working_dir")
        if not wd:
            continue
        servico = lab.get("com.docker.compose.service", "?")
        c = {
            "nome": nome,
            "projeto": projeto,
            "servico": servico,
            "working_dir": wd,
            "config_files": lab.get("com.docker.compose.project.config_files", ""),
            "env": {l.split("=", 1)[0]: l.split("=", 1)[1] for l in d["Config"]["Env"] if "=" in l},
            # o que o processo recebeu de argumento (#3476): o `command` do compose, servido
            "cmd": d["Config"].get("Cmd") or [],
            "imagem": d["Config"].get("Image") or "",
            "started_at": (d.get("State") or {}).get("StartedAt"),
        }
        if filtro:
            stk = stack_do_container(c)
            rel = origem_release(wd)
            fam = rel[0] if rel else ""
            curta = fam[len("platafirma-"):] if fam.startswith("platafirma-") else fam
            candidatos = {nome, projeto, servico}
            if stk:
                candidatos.add(stk)
            if fam:
                candidatos.add(fam)
            if curta:
                candidatos.add(curta)
            if f"platafirma-{filtro}" == projeto:
                candidatos.add(filtro)
            if filtro not in candidatos:
                continue
            # filtro que e slug de stack confere so os conteineres DESSA stack. A familia
            # (curta ou completa) casava tambem os de outra stack do mesmo repositorio — a
            # bancada-rastreador, que a promocao declara fora — e a conferencia no ar do
            # `release promover rastreador` acusava DERIVA nela e revertia a promocao boa.
            if (stk and stk != filtro and filtro not in (nome, projeto, servico)
                    and any(s.get("slug") == filtro for s in _topologia())):
                continue
        yield c


PROD_RAIZ = os.environ.get("PF_RELEASE_RAIZ", "/opt/platafirma")


def origem_release(caminho):
    """(familia, sha) quando `caminho` mora em <PROD_RAIZ>/<familia>/<sha de 40 hex>/;
    senao None."""
    real = os.path.realpath(caminho)
    raiz = os.path.realpath(PROD_RAIZ)
    if not real.startswith(raiz + os.sep):
        return None
    partes = real[len(raiz) + 1:].split(os.sep)
    if len(partes) >= 2 and len(partes[1]) == 40 and all(ch in "0123456789abcdef" for ch in partes[1]):
        return partes[0], partes[1]
    return None


def sha_current(familia):
    """sha para onde <PROD_RAIZ>/<familia>/current aponta, ou None."""
    try:
        alvo = os.path.basename(os.readlink(os.path.join(PROD_RAIZ, familia, "current")))
    except OSError:
        return None
    return alvo if len(alvo) == 40 else None


def git_estado(caminho):
    rc, topo, _ = sh(["git", "-C", caminho, "rev-parse", "--show-toplevel"])
    if rc != 0:
        return None
    _, sha, _ = sh(["git", "-C", topo, "rev-parse", "--short", "HEAD"])
    _, porcelain, _ = sh(["git", "-C", topo, "status", "--porcelain"])
    linhas = [l for l in porcelain.splitlines() if l.strip()]
    # nao-rastreado e lixo de runtime; rastreado modificado e edicao que so existe aqui
    # (exceto artefato compilado pela propria promocao da release, DT 1501).
    modificado = [l for l in linhas if not l.startswith("??")]
    nao_rastreado = sum(1 for l in linhas if l.startswith("??"))
    _, ref, _ = sh(["git", "-C", topo, "rev-parse", "--abbrev-ref", "HEAD"])
    _, atras, _ = sh(["git", "-C", topo, "rev-list", "--count", "HEAD..origin/main"])
    return {"topo": topo, "sha": sha, "ref": ref, "modificado": modificado,
            "nao_rastreado": nao_rastreado,
            "atras": int(atras) if atras.isdigit() else None}


# --- cofre da stack para renderizar o compose (incidente 27/09) --------------
# O compose interpola segredo do cofre (`${POSTGRES_PASSWORD:?defina segredos/rag/...}`), e
# quem sobe a stack (bin/_release/stack) o materializa em env-file. Renderizar sem ele fazia
# toda stack com segredo sair "nao consegui renderizar" — e a mensagem, lida como causa, mandou
# um diagnostico de incidente para o lugar errado. Aqui o cofre entra no ambiente do `docker
# compose config` (nunca em arquivo), com a mesma regra do ajudante: um arquivo por variavel,
# nome valido, uma linha. Valor de segredo NUNCA sai no relato: `mascarar` troca por ***.
INSTANCIA = os.environ.get("PLATAFIRMA_INSTANCIA", "/srv/platafirma/casa")
_TOPO = None


def _topologia():
    global _TOPO
    if _TOPO is None:
        try:
            _TOPO = topologia.carregar_topologia_projecao()
        except Exception:
            rc, out, _ = sh([os.path.join(BIN_IRMAOS, "acervo"), "stack", "ver", "--json"])
            try:
                _TOPO = json.loads(out) if rc == 0 and out else []
            except ValueError:
                _TOPO = []
    return _TOPO


_composes = topologia.composes_da_stack


def stack_do_container(c, topologia_lista=None):
    """slug da stack (projeção de stacks) cujo compose declarado e o do container. Delegado a lib/topologia.py."""
    return topologia.stack_do_container(c, _topologia() if topologia_lista is None else topologia_lista)


_PADRAO_RESUMO_SEGREDO = re.compile(r"sha256:([0-9a-f]{64})")


def segredos_da_stack(slug):
    """{NOME: 'sha256:<hex>'} calculado do lado de quem guarda o segredo (`seg segredo resumo`),
    sem abrir arquivo do cofre nem trafegar o valor em texto claro."""
    if not slug:
        return {}
    seg_local = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "seg"))
    seg_bin = seg_local if os.path.isfile(seg_local) else os.path.join(BIN_IRMAOS, "seg")
    env_seg = dict(os.environ)
    env_seg["PLATAFIRMA_INSTANCIA"] = INSTANCIA
    env_seg["SEG_SECRETS_DIR"] = os.path.join(INSTANCIA, "segredos")
    rc, out, _ = sh([seg_bin, "segredo", "resumo", str(slug)], env=env_seg)
    if rc != 0 or not out:
        return {}
    vals = {}
    for linha in out.splitlines():
        partes = linha.strip().split(None, 1)
        if len(partes) == 2 and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", partes[0]) and _PADRAO_RESUMO_SEGREDO.fullmatch(partes[1]):
            vals[partes[0]] = partes[1]
    return vals


_SEGREDOS_VISTOS = set()


def mascarar(valor):
    """Troca por *** todo resumo de segredo (sha256:<hex>) ou segredo registrado nesta execucao."""
    s = _PADRAO_RESUMO_SEGREDO.sub("***", str(valor))
    for seg in sorted(_SEGREDOS_VISTOS, key=len, reverse=True):
        if len(seg) >= 4 and seg in s:
            s = s.replace(seg, "***")
    return s


def _valor_confere(declarado, servido):
    """Compara valor declarado do compose com o servido no conteiner.
    Quando `declarado` contem resumo(s) `sha256:<hex>` vindos de `seg segredo resumo`,
    compara pelo SHA-256 do trecho correspondente em `servido`, sem ler o segredo."""
    decl_s = "" if declarado is None else str(declarado)
    serv_s = "" if servido is None else str(servido)
    if decl_s == serv_s:
        return True
    matches = list(_PADRAO_RESUMO_SEGREDO.finditer(decl_s))
    if not matches:
        return False
    if len(matches) == 1 and matches[0].span() == (0, len(decl_s)):
        esperado = matches[0].group(1)
        return hashlib.sha256(serv_s.encode("utf-8")).hexdigest() == esperado
    # Segredo(s) interpolado(s) dentro de string maior (ex.: DSN)
    partes_re = ["\\A"]
    pos = 0
    esperados = []
    for m in matches:
        partes_re.append(re.escape(decl_s[pos:m.start()]))
        partes_re.append("(.+)")
        esperados.append(m.group(1))
        pos = m.end()
    partes_re.append(re.escape(decl_s[pos:]))
    partes_re.append("\\Z")
    casou = re.match("".join(partes_re), serv_s, re.DOTALL)
    if not casou:
        return False
    for idx, esp in enumerate(esperados, 1):
        trecho = casou.group(idx)
        if trecho != f"sha256:{esp}" and hashlib.sha256(trecho.encode("utf-8")).hexdigest() != esp:
            return False
    return True


def env_declarado(c):
    arquivos = [f for f in c["config_files"].split(",") if f]
    base = ["docker", "compose"]
    for f in arquivos:
        base += ["-f", f]
    cofre = segredos_da_stack(stack_do_container(c))
    _SEGREDOS_VISTOS.update(cofre.values())
    env_extra = dict(os.environ)
    env_extra.setdefault("PLATAFIRMA_INSTANCIA", INSTANCIA)
    rel = origem_release(c["working_dir"])
    if rel and rel[1]:
        env_extra["PF_RELEASE_SHA"] = rel[1]
    if cofre:
        env_extra.update(cofre)
    kw = {"env": env_extra}
    # `--profile "*"`: sem isso, servico sob profile (o rag-api esta em `serving`) some do
    # config renderizado e a conferencia acusa ausencia que nao existe.
    rc, out, err = sh(base + ["--profile", "*", "config", "--format", "json"], cwd=c["working_dir"], **kw)
    if rc != 0:
        rc, out, err = sh(base + ["config", "--format", "json"], cwd=c["working_dir"], **kw)
    if rc != 0:
        return None, err.splitlines()[-1] if err else "docker compose config falhou"
    try:
        cfg = json.loads(out)
    except Exception as e:
        return None, str(e)
    svc = (cfg.get("services") or {}).get(c["servico"])
    if svc is None:
        return None, f"servico {c['servico']} ausente no config renderizado"
    _SVC_DECLARADO[c["nome"]] = svc   # o gate de e-mail le o `command` daqui, sem renderizar de novo
    return {k: ("" if v is None else str(v)) for k, v in (svc.get("environment") or {}).items()}, None


def _resolver_compose_stack(caminho):
    if os.path.exists(caminho):
        return caminho
    prefixo = "/opt/platafirma/current/"
    if caminho.startswith(prefixo):
        resto = caminho[len(prefixo):]
        curta, _, rel = resto.partition("/")
        if curta and rel:
            cand = os.path.join(PROD_RAIZ, f"platafirma-{curta}", "current", rel)
            if os.path.exists(cand):
                return cand
    return caminho


def _compose_sob_demanda(caminho):
    """True quando o compose base declara `x-platafirma: {sob_demanda: true}`."""
    try:
        with open(caminho, encoding="utf-8") as f:
            texto = f.read()
    except OSError:
        return False
    try:
        import yaml
        doc = yaml.safe_load(texto) or {}
        return (doc.get("x-platafirma") or {}).get("sob_demanda") is True
    except Exception:
        pass
    em_bloco = False
    for linha in texto.splitlines():
        limpa = linha.split("#", 1)[0].rstrip()
        if not limpa.strip():
            continue
        if not linha[0].isspace():
            em_bloco = limpa.strip() == "x-platafirma:"
        elif em_bloco and re.match(r"^\s+sob_demanda\s*:\s*true\s*$", limpa, re.IGNORECASE):
            return True
    return False


def _ausencia_esperada(alvo):
    """Motivo legitimo para `conferir servico <alvo>` nao achar container em execucao, ou None."""
    stack = next((s for s in _topologia() if s.get("slug") == alvo), None)
    if not stack:
        return None
    via = ((stack.get("reversao") or {}).get("via") or "").strip()
    if via in ("catalogo", "teste"):
        return f"stack {alvo} de {via} — nao sobe container"
    composes = [_resolver_compose_stack(c) for c in _composes(stack)]
    if not composes:
        return f"stack {alvo} sem compose no registro"
    if _compose_sob_demanda(composes[0]):
        return f"stack {alvo} sob demanda e parada"
    if all(os.path.exists(c) for c in composes):
        base = ["docker", "compose"]
        for c in composes:
            base += ["-f", c]
        override = os.path.join(INSTANCIA, "deploy", alvo, "compose.override.yaml")
        if os.path.isfile(override):
            base += ["-f", override]
        for p in (stack.get("profiles") or []):
            base += ["--profile", str(p)]
        env = dict(os.environ)
        env.update(segredos_da_stack(alvo))
        fam = stack.get("repo") or ""
        sha_fam = sha_current(fam) if fam else None
        if sha_fam:
            env.setdefault("PF_RELEASE_SHA", sha_fam)
        env.setdefault("PLATAFIRMA_INSTANCIA", INSTANCIA)
        rc, out, _ = sh(base + ["config", "--services"], env=env)
        if rc == 0 and not out.strip():
            return f"stack {alvo} sem servicos ativos no compose"
    return None


# _inalterada_por_desenho removida: toda stack de pe deve servir do current.


# --- filtro de e-mail dos gates oauth2-proxy ----------------------------------------------
# O oauth2-proxy autoriza o e-mail que casa o dominio OU consta da lista, e `*` casa todos: com
# `--email-domain=*` junto da lista, a lista deixou de filtrar ninguem nos cinco gates e nada
# acusou. A regra olha o que o gate DECLARA (`command` do compose renderizado) e o que SERVE
# (`Cmd` do conteiner), e o mesmo por env, que o oauth2-proxy le igual a flag.
_SVC_DECLARADO = {}   # nome do conteiner -> servico renderizado por env_declarado nesta execucao


def _args_do_comando(cmd):
    """O `command` do compose (lista, ou string de shell) como lista de argumentos."""
    if isinstance(cmd, str):
        try:
            return shlex.split(cmd)
        except ValueError:
            return cmd.split()
    return [str(a) for a in (cmd or [])]


def _e_gate(servico, imagem):
    return str(servico or "").startswith("oauth2-proxy") or "oauth2-proxy" in str(imagem or "")


def divergencia_do_gate(args, env=None):
    """None quando o gate tem filtro de e-mail que filtra; senao o motivo, em uma frase.

    Divergente: curinga junto da lista (a lista nao filtra), curinga sozinho (aceita todo
    e-mail autenticado) e nem lista nem dominio (nao filtra). Conforme: lista sem curinga, ou
    dominio especifico sem curinga."""
    dominios, lista = [], False
    for i, a in enumerate(args):
        flag, igual, valor = a.partition("=")
        if flag not in ("--email-domain", "--authenticated-emails-file"):
            continue
        if not igual:
            valor = args[i + 1] if i + 1 < len(args) and not args[i + 1].startswith("--") else ""
        if flag == "--email-domain":
            dominios += [d.strip() for d in valor.split(",") if d.strip()]
        elif valor.strip():
            lista = True
    env = env or {}
    dominios += [d.strip() for d in str(env.get("OAUTH2_PROXY_EMAIL_DOMAINS") or "").split(",") if d.strip()]
    lista = lista or bool(str(env.get("OAUTH2_PROXY_AUTHENTICATED_EMAILS_FILE") or "").strip())
    curinga = "*" in dominios
    if curinga and lista:
        return ("--email-domain=* junto de --authenticated-emails-file: o curinga casa todo e-mail "
                "e a lista nao filtra ninguem")
    if curinga:
        return "--email-domain=* sem lista de e-mails: o gate aceita qualquer e-mail autenticado"
    if not lista and not dominios:
        return "sem --authenticated-emails-file nem --email-domain: o gate nao filtra e-mail"
    return None


_DAEMONS_LEITOR_ESCRITOR = (
    ("leitor", "/run/platafirma/leitor/leitor.sock"),
    ("escritor", "/run/platafirma/escritor.sock"),
)


def _extrair_sha_daemon(resp):
    """Extrai o sha git (7..40 hex) declarado no quadro saude do daemon (DT #1525)."""
    for bruto in (resp.get("sha"), resp.get("release")):
        texto = str(bruto or "").strip().rstrip("/")
        if not texto:
            continue
        cand = os.path.basename(texto)
        if 7 <= len(cand) <= 40 and all(c in "0123456789abcdefABCDEF" for c in cand):
            return cand.lower()
    return ""


def _sondar_daemon_unix(caminho_sock, timeout_s=2.0):
    """Envia quadro `saude` (versao=1) ao soquete AF_UNIX do daemon e devolve o JSON."""
    import socket as _socket
    import struct as _struct

    sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    sock.settimeout(timeout_s)
    try:
        sock.connect(str(caminho_sock))
        payload = json.dumps({"versao": 1, "tipo": "saude"}).encode("utf-8")
        sock.sendall(_struct.pack("!I", len(payload)) + payload)
        cab = b""
        while len(cab) < 4:
            bloco = sock.recv(4 - len(cab))
            if not bloco:
                raise EOFError("conexao encerrada antes do cabecalho")
            cab += bloco
        (tam,) = _struct.unpack("!I", cab)
        if tam <= 0 or tam > 512 * 1024:
            raise ValueError(f"quadro de saude invalido: {tam} bytes")
        corpo = b""
        while len(corpo) < tam:
            bloco = sock.recv(tam - len(corpo))
            if not bloco:
                raise EOFError("conexao encerrada antes do corpo")
            corpo += bloco
        return json.loads(corpo.decode("utf-8"))
    finally:
        sock.close()


def conferir_daemons_leitor_escritor(alvo=None, *, sockets=None, sha_esperado=None):
    """Confere o sha servido pelos daemons de host leitor e escritor contra a release (DT #1525)."""
    mapa = dict(_DAEMONS_LEITOR_ESCRITOR)
    if sockets:
        mapa.update(sockets)
    if alvo in (None, "", "leitor-escritor"):
        nomes = ("leitor", "escritor")
    elif alvo in mapa:
        nomes = (alvo,)
    else:
        return []

    atual = sha_esperado if sha_esperado is not None else sha_current("platafirma-leitor-escritor")
    itens = []
    for nome in nomes:
        sock_path = mapa[nome]
        rotulo = f"{nome}.service (servico leitor-escritor:{nome})"
        try:
            resp = _sondar_daemon_unix(sock_path)
        except PermissionError as exc:
            itens.append((rotulo, resultado.indeterminavel(f"sem permissao no soquete {sock_path}: {exc}")))
            continue
        except (OSError, ValueError, TypeError, EOFError) as exc:
            itens.append((rotulo, resultado.divergente(f"daemon {nome} indisponivel em {sock_path}: {exc}")))
            continue
        if not isinstance(resp, dict) or not resp.get("ok"):
            itens.append((rotulo, resultado.divergente(f"sonda saude de {nome} nao retornou ok: {resp!r}")))
            continue
        sha_servido = _extrair_sha_daemon(resp)
        if not sha_servido:
            itens.append((
                rotulo,
                resultado.divergente(
                    f"daemon {nome} nao declarou sha de codigo (release={resp.get('release')!r})"
                ),
            ))
            continue
        if not atual:
            itens.append((rotulo, resultado.indeterminavel("current de platafirma-leitor-escritor ilegivel")))
            continue
        atual_low = atual.lower()
        if not (atual_low.startswith(sha_servido) or sha_servido.startswith(atual_low)):
            itens.append((
                rotulo,
                resultado.divergente(
                    f"serve {sha_servido[:7]}, current de platafirma-leitor-escritor e {atual_low[:7]}"
                ),
            ))
            continue
        itens.append((rotulo, resultado.conforme()))
    return itens


def conferir_servico(alvo, como_json=False):
    if alvo == "porta":
        itens_porta = conferir_stack_porta()
        if not como_json:
            print("\n## conferir servico porta — regra 4406.r2")
            for nome_r, ver_r in itens_porta:
                marca = {"conforme": "ok ", "divergente": "NAO", "indeterminavel": "?? "}[ver_r.estado]
                print(f"    {marca}: {nome_r:<28} {ver_r.motivo or 'conforme'}")
            print()
        return resultado.relatorio("servico", alvo, itens_porta, _sha_release(), como_json=como_json)
    if alvo in ("leitor-escritor", "leitor", "escritor"):
        itens_le = conferir_daemons_leitor_escritor(alvo)
        if not como_json:
            print(f"\n## conferir servico {alvo} — daemons de host")
            for nome_r, ver_r in itens_le:
                marca = {"conforme": "ok ", "divergente": "NAO", "indeterminavel": "?? "}[ver_r.estado]
                print(f"    {marca}: {nome_r:<40} {ver_r.motivo or 'conforme'}")
            print()
        return resultado.relatorio("servico", alvo, itens_le, _sha_release(), como_json=como_json)
    vistos = 0
    itens = []
    _SVC_DECLARADO.clear()
    for c in containers(alvo):
        vistos += 1
        dentro_de_deploy = os.path.realpath(c["working_dir"]).startswith(os.path.realpath(DEPLOY))
        g = git_estado(c["working_dir"])
        divergencias = []
        nome_item = f"{c['nome']} (servico {c['servico']})"
        if not como_json:
            print(f"\n### {c['nome']}  (servico {c['servico']})")
            print(f"    sobe de : {c['working_dir']}")
        # Container de pe apontando working_dir removido do disco e deriva grave, nao
        # ausencia silenciosa: git_estado volta None por nao achar o dir, e sem esta
        # linha a conferencia passaria batido. E divergencia SOMADA (nao terminal): as
        # demais checagens abaixo — fora de deploy, env — seguem valendo, e a guarda em
        # sh() ja impede o FileNotFoundError que estourava aqui (#3057 item 5).
        if not os.path.isdir(c["working_dir"]):
            divergencias.append(
                f"working_dir nao existe no disco: {c['working_dir']} — "
                "container servindo de diretorio removido")
            if not como_json:
                print(f"    SUMIU   : working_dir nao existe no disco — container servindo de diretorio removido")
        # Procedencia: o servido sobe de /opt/platafirma/<familia>/<sha>/,
        # a arvore que `release promover` materializa. Conforme = o sha dessa arvore e o
        # current da familia; outro sha e stack atras (ou a frente) do codigo no ar. O
        # worktree de deploy na bancada e a forma antiga, ainda aceita; qualquer outro
        # lugar e producao subindo de clone de trabalho.
        rel = origem_release(c["working_dir"])
        if rel:
            fam, sha_c = rel
            atual = sha_current(fam)
            if not como_json:
                print(f"    release : {fam} @ {sha_c[:7]} (current {atual[:7] if atual else 'ilegivel'})")
            if not atual:
                divergencias.append(f"current da familia {fam} ilegivel — procedencia nao se confirma")
            elif atual != sha_c:
                divergencias.append(
                    f"serve {sha_c[:7]} da release, mas o current de {fam} e {atual[:7]} — stack fora do current")
                if not como_json:
                    print(f"    DERIVA  : serve {sha_c[:7]}, current de {fam} e {atual[:7]}")
        elif not dentro_de_deploy:
            divergencias.append("nao e worktree de deploy — producao sobe de clone de trabalho")
            if not como_json:
                print("    DERIVA  : nao e worktree de deploy — producao sobe de clone de trabalho")
        if g:
            if not como_json:
                print(f"    ref     : {g['ref']}@{g['sha']}")
                if g["atras"]:
                    print(f"    ATRAS   : {g['atras']} commits atras de origin/main")
            if g["modificado"]:
                divergencias.append(
                    f"{len(g['modificado'])} arquivo(s) rastreado(s) so existem aqui: "
                    + ", ".join(g["modificado"][:5])
                )
                if not como_json:
                    print(f"    EDITADO : {len(g['modificado'])} arquivo(s) rastreado(s) so existem aqui")
                    for l in g["modificado"][:5]:
                        print(f"              {l}")
            if not como_json and g["nao_rastreado"]:
                print(f"    lixo    : {g['nao_rastreado']} caminho(s) nao rastreado(s)")

        # #3476: o filtro de e-mail do gate, lido do que o conteiner SERVE. Defeito provado no
        # servido nao espera o compose renderizar.
        gate = _e_gate(c["servico"], c.get("imagem"))
        gate_servido = divergencia_do_gate(_args_do_comando(c.get("cmd")), c["env"]) if gate else None
        if gate_servido:
            divergencias.append(f"gate {c['nome']} (servico {c['servico']}) servido: {gate_servido}")
            if not como_json:
                print(f"    GATE    : servido — {gate_servido}")

        # nao conseguir renderizar o compose e indeterminavel, nao
        # divergente — nao saber nao pode contar como "achei defeito".
        decl, erro = env_declarado(c)
        if decl is None:
            if not como_json:
                print(f"    ENV     : nao consegui renderizar o compose — {erro}")
            motivo = "; ".join(divergencias + [f"nao consegui renderizar o compose — {erro}"])
            if gate_servido:
                # o que o conteiner serve ja prova o defeito: nao vira "nao consegui olhar"
                itens.append((nome_item, resultado.divergente(motivo, desde=c.get("started_at"))))
            else:
                itens.append((nome_item, resultado.indeterminavel(motivo, desde=c.get("started_at"))))
            continue
        svc = _SVC_DECLARADO.pop(c["nome"], None)
        if gate and svc is not None:
            gate_decl = divergencia_do_gate(
                _args_do_comando(svc.get("command")),
                {k: str(v) for k, v in (svc.get("environment") or {}).items() if v is not None})
            if gate_decl:
                divergencias.append(f"gate {c['nome']} (servico {c['servico']}) declarado: {gate_decl}")
                if not como_json:
                    print(f"    GATE    : declarado — {gate_decl}")
        servido = c["env"]
        for k in sorted(decl):
            d_m = mascarar(decl[k])
            if k not in servido:
                divergencias.append(f"{k} declarado e nao servido (declarado={d_m!r})")
                if not como_json:
                    print(f"    AUSENTE : {k} declarado e nao servido (declarado={d_m!r})")
            elif not _valor_confere(decl[k], servido[k]):
                # variavel que carrega segredo: o servido divergente pode ser o segredo
                # anterior, que o cofre ja nao tem para mascarar — some inteiro.
                s_m = "***" if d_m != decl[k] else mascarar(servido[k])
                divergencias.append(f"{k} declarado={d_m!r} servido={s_m!r}")
                if not como_json:
                    print(f"    DIFERE  : {k} declarado={d_m!r} servido={s_m!r}")
        if not divergencias and not como_json:
            print(f"    env     : {len(decl)} variaveis, todas conferem")
        if divergencias:
            itens.append((nome_item, resultado.divergente("; ".join(divergencias), desde=c.get("started_at"))))
        else:
            itens.append((nome_item, resultado.conforme(desde=c.get("started_at"))))
    if alvo and vistos == 0:
        motivo_ausencia = _ausencia_esperada(alvo)
        if motivo_ausencia:
            if not como_json:
                print(f"\n    dispensada: {motivo_ausencia}\n")
            return resultado.relatorio("servico", alvo, itens, _sha_release(), como_json=como_json)
        msg = f"nenhum container em execucao com o nome {alvo!r} — nao confundir com conferido"
        if como_json:
            print(json.dumps({"erro": msg}))
        else:
            print(f"\n{msg}")
        return 1
    if not alvo:
        itens_le = conferir_daemons_leitor_escritor(None)
        if itens_le and not como_json:
            print("\n## daemons de host — leitor-escritor")
            for nome_r, ver_r in itens_le:
                marca = {"conforme": "ok ", "divergente": "NAO", "indeterminavel": "?? "}[ver_r.estado]
                print(f"    {marca}: {nome_r:<40} {ver_r.motivo or 'conforme'}")
        itens.extend(itens_le)
    if not como_json:
        print()
    return resultado.relatorio("servico", alvo, itens, _sha_release(), como_json=como_json)


# --- classe: verbo ----------------------------------------------------------

def e_script(caminho):
    try:
        with open(caminho, "rb") as f:
            return f.read(2) == b"#!"
    except OSError:
        return False


def cabecalho(caminho):
    """Le as tres linhas declaradas do contrato. Ausencia se reporta, nao se adivinha."""
    campos = {"proposito": None, "capacidade": None, "dono": None, "componente": None}
    try:
        with open(caminho, "r", errors="replace") as f:
            linhas = [next(f, "") for _ in range(12)]
    except OSError:
        return campos
    for i, l in enumerate(linhas):
        s = l.strip()
        if not s.startswith("#"):
            continue
        s = s.lstrip("#").strip()
        low = s.lower()
        if low.startswith("capacidade:"):
            campos["capacidade"] = s.split(":", 1)[1].strip()
        elif low.startswith("componente:"):
            campos["componente"] = s.split(":", 1)[1].strip()
        elif low.startswith("dono:"):
            campos["dono"] = s.split(":", 1)[1].strip()
        elif i == 1 and ("—" in s or " - " in s):
            campos["proposito"] = s
    return campos


def origem(nome, caminho):
    """Classifica de onde o verbo vem:
    Candidatos em ordem fixa:
    1. /opt/platafirma/current/harness/bin/<verbo>
    2. ~/AI/platafirma-harness/bin/<verbo>
    Vereditos em tres palavras:
    - symlink-release
    - copia-identica-ao-repo
    - divergente-do-repo
    """
    if not e_script(caminho):
        return "terceiro", "binario instalado"

    # Candidato 1: release — o servido e var/prod/platafirma-harness/current/bin (spec_release §2;
    # /opt/platafirma e a morada vigente, aceita ate ser desmontada.
    prod_raiz = os.environ.get("PF_PROD_RAIZ", os.path.join(RAIZ, "var", "prod")).rstrip(os.sep)
    fam_bin = os.path.join(prod_raiz, "platafirma-harness")
    opt_dir = "/opt/platafirma"
    cand_release = os.path.join(fam_bin, "current", "bin", nome)
    # o servido nao precisa ser symlink pra ser release — em
    # producao o binario E o arquivo real sob a release (r-x), nao um link pra ela.
    # Testar isso ANTES de cair no Candidato 2 evita o falso positivo medido em 25/09
    # (`release conferir verbo` classificando infra/lint/teste/deploy/migrar como
    # "copia-identica-ao-repo" so porque HARNESS, sob `release conferir`, ja aponta
    # pra a propria release, e o arquivo la nao e link).
    release_raiz = (os.environ.get("PLATAFIRMA_RELEASE")
                     or os.environ.get("PF_RELEASE_RAIZ", "/opt/platafirma")).rstrip(os.sep)
    caminho_real = os.path.realpath(caminho)
    if (caminho_real.startswith(release_raiz + os.sep) or caminho_real.startswith(fam_bin + os.sep)
            or caminho_real == os.path.realpath(cand_release)):
        return "release", caminho_real
    if os.path.islink(caminho):
        destino = os.path.realpath(caminho)
        if (destino == os.path.realpath(cand_release) or destino.startswith(fam_bin + os.sep)
                or destino.startswith(opt_dir + os.sep)):
            return "symlink-release", destino
        nome_destino = os.path.basename(destino)
        if nome_destino != nome and (os.path.exists(os.path.join(BIN, nome_destino))
                                     or os.path.exists(os.path.join(HARNESS, "bin", nome_destino))):
            return "symlink-alias", destino

    # Candidato 2: repo
    cand_repo = os.path.join(HARNESS, "bin", nome)
    if os.path.exists(cand_repo):
        if os.path.realpath(caminho) == os.path.realpath(cand_repo):
            return "copia-identica-ao-repo", cand_repo
        rc, _, _ = sh(["diff", "-q", caminho, cand_repo])
        if rc == 0:
            return "copia-identica-ao-repo", cand_repo
        return "divergente-do-repo", cand_repo

    return "so-no-host", "sem contraparte em repo"


_CAPACIDADES_OLARIA = {}


def _olaria_post(rota, corpo, timeout=15):
    """POST JSON para a Olaria usando OLARIA_URL e _olaria_chave().
    Devolve (status, dict | None, erro | None)."""
    url = os.environ.get("OLARIA_URL", "http://127.0.0.1:8103").rstrip("/")
    chave = _olaria_chave()
    if not chave:
        return None, None, "chave de servico da Olaria ausente (OLARIA_CHAVE)"
    req = urllib.request.Request(
        f"{url}{rota}",
        data=json.dumps(corpo).encode("utf-8"),
        method="POST",
        headers={
            "X-Olaria-Chave": chave,
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "conferir-olaria",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw or "{}"), None
    except urllib.error.HTTPError as err:
        try:
            raw = err.read().decode("utf-8", errors="replace")
            dado = json.loads(raw or "{}")
        except Exception:
            dado = {"erro": str(err)}
        return err.code, dado, f"Olaria respondeu {err.code}: {dado.get('erro') or err}"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as err:
        return None, None, f"Olaria fora do ar ({url}): {err}"


def _slug_olaria(valor, prefixo):
    if isinstance(valor, list):
        valor = valor[0] if valor else None
    if not isinstance(valor, str) or not valor.strip():
        return None
    s = valor.strip()
    return s[len(prefixo):] if s.startswith(prefixo) else s


def _capacidades_olaria():
    """Carrega as capacidades da Olaria (chave, mãe componente-de e persona sob-autoridade-de).
    Cacheado por (OLARIA_URL, OLARIA_CHAVE). Devolve (dict_slug_info | None, erro | None)."""
    url = os.environ.get("OLARIA_URL", "http://127.0.0.1:8103").rstrip("/")
    chave = _olaria_chave()
    chave_cache = (url, chave)
    if chave_cache in _CAPACIDADES_OLARIA:
        return _CAPACIDADES_OLARIA[chave_cache], None

    def _extrair_fichas_de_yaml(texto_yaml):
        try:
            import yaml as _yaml
            doc = _yaml.safe_load(texto_yaml)
            if isinstance(doc, dict) and isinstance(doc.get("fichas"), list):
                return doc["fichas"]
        except Exception:
            pass
        # fallback sem PyYAML (python3 de sistema pode nao ter PyYAML):
        # le blocos `- chave: capacidade:<slug>` e ligacoes `componente-de` / `sob-autoridade-de`
        achadas = []
        atual = None
        for linha in (texto_yaml or "").splitlines():
            m_ch = re.match(r"^\s*-\s+chave\s*:\s*[\"']?([^\"'#\n]+)[\"']?", linha)
            if m_ch:
                atual = {"chave": m_ch.group(1).strip(), "ligacoes": {}}
                achadas.append(atual)
                continue
            if atual is None:
                continue
            m_mae = re.match(r"^\s*componente-de\s*:\s*[\"']?([^\"'#\n]+)[\"']?", linha)
            if m_mae:
                atual["ligacoes"]["componente-de"] = m_mae.group(1).strip()
                continue
            m_per = re.match(r"^\s*sob-autoridade-de\s*:\s*[\"']?([^\"'#\n]+)[\"']?", linha)
            if m_per:
                atual["ligacoes"]["sob-autoridade-de"] = m_per.group(1).strip()
        return achadas

    status, corpo, erro = _olaria_post("/ler", {"classe": "capacidade", "chaves": [], "fichas": True})
    caps = {}
    if not erro and status == 200 and isinstance(corpo, dict):
        fichas = corpo.get("fichas")
        if not (isinstance(fichas, list) and fichas) and isinstance(corpo.get("yaml"), str):
            fichas = _extrair_fichas_de_yaml(corpo["yaml"])
        if isinstance(fichas, list) and fichas:
            for f in fichas:
                if not isinstance(f, dict):
                    continue
                ch = str(f.get("chave") or "").strip()
                if not ch:
                    continue
                slug = ch[len("capacidade:"):] if ch.startswith("capacidade:") else ch
                lig = f.get("ligacoes") if isinstance(f.get("ligacoes"), dict) else {}
                mae = lig.get("componente-de") or f.get("componente-de")
                persona = lig.get("sob-autoridade-de") or f.get("sob-autoridade-de")
                caps[slug] = {
                    "chave": ch,
                    "mae": _slug_olaria(mae, "capacidade:"),
                    "persona": _slug_olaria(persona, "persona:"),
                }
        elif isinstance(corpo.get("chaves"), list):
            for ch in corpo["chaves"]:
                ch_s = str(ch).strip()
                if not ch_s:
                    continue
                slug = ch_s[len("capacidade:"):] if ch_s.startswith("capacidade:") else ch_s
                caps[slug] = {"chave": ch_s, "mae": None, "persona": None}

    if not caps:
        st2, corpo2, erro2 = _olaria_post("/listar", {"classe": "capacidade"})
        if erro2 or st2 != 200 or not isinstance(corpo2, dict):
            return None, erro or erro2 or f"Olaria respondeu {status}"
        if isinstance(corpo2.get("chaves"), list):
            for ch in corpo2["chaves"]:
                ch_s = str(ch).strip()
                if not ch_s:
                    continue
                slug = ch_s[len("capacidade:"):] if ch_s.startswith("capacidade:") else ch_s
                caps[slug] = {"chave": ch_s, "mae": None, "persona": None}

    if not caps:
        return None, "Olaria nao retornou nenhuma capacidade"
    _CAPACIDADES_OLARIA[chave_cache] = caps
    return caps, None


def _capacidade_do_mapa(cap):
    """Slug da capacidade que o cabecalho declara: `filha` ou `mae/filha` dao a filha."""
    alvo = (cap or "").strip().lower()
    if alvo.startswith("capacidade:"):
        alvo = alvo[len("capacidade:"):]
    return alvo.split("/")[-1]


def _capacidade_veredito(cap):
    """Veredito da capacidade `cap`, conferindo contra as capacidades da Olaria
    (com mãe e persona). Se a Olaria não responder, devolve indeterminavel (exit 5),
    sem mascarar divergência de capacidade."""
    caps, erro = _capacidades_olaria()
    if caps is None:
        return resultado.indeterminavel(erro or f"Olaria indisponivel para conferir {cap!r}")
    c = (cap or "").strip().lower()
    if c.startswith("capacidade:"):
        c = c[len("capacidade:"):]
    slug = _capacidade_do_mapa(c)
    if slug not in caps:
        return resultado.divergente(f"capacidade {cap!r} nao existe na Olaria")
    if "/" in c:
        mae = c.rsplit("/", 1)[0]
        if caps[slug]["mae"] != mae:
            return resultado.divergente(
                f"na Olaria, a mae de {slug!r} e {caps[slug]['mae'] or 'nenhuma'}, nao {mae!r}")
    return resultado.conforme()


def _desde_familia(familia):
    """`no_ar_desde` de `release estado <familia> --json` — fonte de "desde" quando a
    classe (verbo, hoje) nao tem data melhor por item."""
    raiz_bin = BIN_IRMAOS
    rc, out, _ = sh([os.path.join(raiz_bin, "release"), "estado", familia, "--json"])
    if rc != 0 or not out.strip():
        return None
    try:
        dado = json.loads(out)
    except ValueError:
        return None
    return dado.get("no_ar_desde")


# A chave e o ato, ou o ato e a opcao que separa o modo (`trocar --embedder`).
_RE_LINHA_DE_ATO = re.compile(
    r"^#\s*(face|rotulo|volta|atalho)\s*:\s*([A-Za-z0-9_-]+(?:\s+--[A-Za-z0-9_-]+)?)\s*=\s*(.*?)\s*$")


def _atos_de_face_sem_texto(caminho):
    """[(ato, [campos que faltam])] dos atos que o cabecalho poe numa face e que nao trazem
    `rotulo:` e `volta:`. Cada campo e uma linha por ato, na forma
    de `le:` e `escreve:` (`# face: <ato>=<face>`). Le o bloco de comentario do topo, sem o
    limite de 12 linhas de cabecalho(): os atos de um verbo grande passam disso.

    Ato de exclusao nao declara face e nao entra. Valor vazio conta como falta. Nao mede o
    texto do rotulo: quem escreve e o dono do verbo, e a prosa nao se confere por regex."""
    faces, rotulos, voltas = {}, {}, {}
    try:
        with open(caminho, "r", errors="replace") as f:
            for i, linha in enumerate(f):
                if i >= 400:
                    break
                if i == 0 and linha.startswith("#!"):
                    continue
                s = linha.strip()
                if not s.startswith("#"):
                    if s == "":
                        continue
                    break
                m = _RE_LINHA_DE_ATO.match(s)
                if not m:
                    continue
                campo, ato, valor = m.group(1), m.group(2), m.group(3)
                alvo_dict = {"face": faces, "rotulo": rotulos, "volta": voltas}.get(campo)
                if alvo_dict is not None:
                    alvo_dict[ato] = valor
    except OSError:
        return []
    saida = []
    for ato, face in faces.items():
        if not face:
            continue
        # Ato cujos modos diferem na volta declara o texto do controle uma vez por modo
        # (`trocar --embedder`, `trocar --virar`); a face continua uma so por ato. Com modos,
        # cada modo traz os dois campos e a chave do ato puro deixa de ser exigida.
        modos = sorted({k for d in (rotulos, voltas) for k in d if k.startswith(ato + " --")})
        for chave in modos or [ato]:
            faltam = [c for c, d in (("rotulo:", rotulos), ("volta:", voltas)) if not d.get(chave)]
            if faltam:
                saida.append((chave, faltam))
    return saida


# Mecanismo comum da casca: as tres leituras que a casca
# consome, cada uma do verbo dono do objeto, declaradas por `# mecanismo: <ato>=casca`. Mecanismo novo entra
# por emenda da ADR e por esta lista.
MECANISMOS_DA_CASCA = {
    ("preferencia", "ler"): "casca",
    ("preferencia", "escrever"): "casca",
    ("release", "telas"): "casca",
    ("tarefas", "espera-dono"): "casca",
}
_RE_MECANISMO = re.compile(r"^#\s*(face|mecanismo|rotulo|atalho)\s*:\s*([A-Za-z0-9_-]+)\s*=\s*(.*?)\s*$")


def _mecanismo_fora_da_regra(nome, caminho):
    """[motivo] do cabecalho que declara `casca` em `face:` (a casca e componente, nao face), `mecanismo:` fora
    dos pares permitidos, ou valor de mecanismo que nao e o componente do par. Le o bloco de comentario do
    topo, como `_atos_de_face_sem_texto`."""
    motivos, mecanismos, textos = [], {}, []
    try:
        with open(caminho, "r", errors="replace") as f:
            for i, linha in enumerate(f):
                if i >= 400:
                    break
                if i == 0 and linha.startswith("#!"):
                    continue
                s = linha.strip()
                if not s.startswith("#"):
                    if s == "":
                        continue
                    break
                m = _RE_MECANISMO.match(s)
                if not m:
                    continue
                campo, ato, valor = m.groups()
                if campo == "face" and valor.strip().lower() == "casca":
                    motivos.append(f"face: {ato}=casca — casca e componente, nao face; o ato da casca vai em `mecanismo:`")
                elif campo == "mecanismo":
                    mecanismos[ato] = valor
                elif campo in ("rotulo", "atalho"):
                    textos.append((campo, ato))
    except OSError:
        return []
    for ato, valor in mecanismos.items():
        if MECANISMOS_DA_CASCA.get((nome, ato)) != valor:
            motivos.append(f"mecanismo: {ato}={valor} fora dos pares permitidos")
    return motivos


def conferir_verbo(alvo, como_json=False):
    desde_familia = _desde_familia("platafirma-harness")
    cap_cache = {}
    porcapacidade = {}
    vistos = 0
    itens = []
    avisos = []   # nao pesam no exit: o texto do controle nasce como aviso
    for nome in sorted(os.listdir(BIN)):
        if nome.startswith("_"):
            continue
        caminho = os.path.join(BIN, nome)
        if alvo and alvo != nome:
            continue
        classe, onde = origem(nome, caminho)
        if classe == "terceiro":
            continue
        # PF_CONFERIR_ORIGEM=0: o BIN medido e uma rev materializada (release conferir --ref,
        # gate de promover), nao a instalacao. Ali o arquivo E o repo por construcao, e julgar
        # origem (symlink × copia) nao mede nada — so cabecalho e capacidade valem.
        if os.environ.get("PF_CONFERIR_ORIGEM", "1") == "0":
            classe, onde = "rev", caminho
        # symlink cujo destino tem outro nome e ALIAS de um verbo ja contado: aparece
        # declarado, mas nao entra na conta de capacidade — senao a deprecacao de um verbo
        # o faz reprovar por existir duas vezes.
        #
        # SO E ALIAS SE O DESTINO TAMBEM ESTIVER EXPOSTO EM BIN sob o proprio nome
        # (20/08/2026). Sem esta segunda condicao, `fila` -> `fila_streams.py` caia como
        # alias por causa do sufixo `.py` e nao entrava na conta de capacidade nenhuma —
        # verbo unico do proprio ato, medido como se nao existisse. O nome de arquivo
        # carrega o sufixo porque o modulo TAMBEM e importado pela porta e
        # `controle/tests/test_contrato_fila.py` fazem `import fila_streams`); o symlink
        # e o verbo. Alias de verdade e nome que DUPLICA outro ja exposto, e e so esse
        # caso que a regra de capacidade precisa isentar.
        destino_alias = os.path.realpath(caminho) if os.path.islink(caminho) else onde
        if ((classe.startswith("symlink") or os.path.islink(caminho))
                and os.path.basename(destino_alias) != nome
                and os.path.basename(destino_alias) in os.listdir(BIN)):
            vistos += 1
            if not como_json:
                print(f"\n### {nome}")
                print(f"    alias   : de {os.path.basename(destino_alias)} — nao conta na capacidade")
            itens.append((nome, resultado.Veredito(
                "conforme", desde=desde_familia,
                motivo=f"alias de {os.path.basename(destino_alias)} — nao conta na capacidade")))
            continue
        vistos += 1
        cab = cabecalho(caminho)
        faltando = [k for k in ("proposito", "capacidade", "dono") if not cab[k]]
        problemas = []
        tem_divergencia = False
        tem_indeterminavel = False
        if not como_json:
            print(f"\n### {nome}")
            print(f"    origem  : {classe} — {onde}")
        if classe in ("so-no-host", "divergente", "divergente-do-repo"):
            tem_divergencia = True
            msg_origem = "divergente do repo" if classe == "divergente-do-repo" else "sem origem unica — copia nao e forma valida de instalacao"
            problemas.append(msg_origem)
            if not como_json:
                print(f"    ORIGEM  : {msg_origem}")
        elif classe in ("copia", "copia-identica-ao-repo"):
            # copia identica ainda e copia: instalacao e por release
            tem_divergencia = True
            problemas.append("copia identica por sorte, nao por mecanismo — trocar por symlink")
            if not como_json:
                print("    ORIGEM  : copia identica por sorte, nao por mecanismo — trocar por symlink")
        if faltando:
            tem_divergencia = True
            problemas.append(f"cabecalho incompleto: faltam {', '.join(faltando)}")
            if not como_json:
                print(f"    CABECAL : faltam {', '.join(faltando)}")
        else:
            if not como_json:
                comp = f" componente={cab['componente']}" if cab["componente"] else ""
                print(f"    cabecal : capacidade={cab['capacidade']} dono={cab['dono']}{comp}")
        cap = cab["capacidade"]
        if cap and cap != "orfa":
            if cap not in cap_cache:
                cap_cache[cap] = _capacidade_veredito(cap)
            cap_v = cap_cache[cap]
            if cap_v.estado == "divergente":
                tem_divergencia = True
                problemas.append(f"capacidade {cap!r}: {cap_v.motivo}")
                if not como_json:
                    print(f"    CAPACID : {cap_v.motivo}")
            elif cap_v.estado == "indeterminavel":
                tem_indeterminavel = True
                problemas.append(f"capacidade {cap!r}: {cap_v.motivo}")
                if not como_json:
                    print(f"    capacid?: {cap_v.motivo}")
            else:
                if not como_json:
                    print(f"    capacid : {cap!r} resolvida na Olaria")
        for motivo_mec in _mecanismo_fora_da_regra(nome, caminho):
            tem_divergencia = True
            problemas.append(motivo_mec)
            if not como_json:
                print(f"    MECANISM: {motivo_mec}")
        for ato_face, faltam in _atos_de_face_sem_texto(caminho):
            aviso = f"{nome} {ato_face}: ato de face sem {' nem '.join(faltam)} (aviso, nao reprova)"
            avisos.append(aviso)
            if not como_json:
                print(f"    AVISO   : ato {ato_face} esta numa face e nao declara {' nem '.join(faltam)}")
        # a conta de capacidade e por capacidade do mapa: `dados/analise` e `analise` sao a mesma
        chave = _capacidade_do_mapa(cap) if cap and cap != "orfa" else (cap or "(nao declarada)")
        porcapacidade.setdefault(chave, []).append(nome)
        motivo = "; ".join(problemas) if problemas else None
        if tem_divergencia:
            itens.append((nome, resultado.divergente(motivo, desde=desde_familia)))
        elif tem_indeterminavel:
            itens.append((nome, resultado.indeterminavel(motivo, desde=desde_familia)))
        else:
            itens.append((nome, resultado.conforme(desde=desde_familia)))

    if alvo and vistos == 0:
        msg = f"{alvo!r} nao e verbo da plataforma em {BIN} — ou nao existe, ou e ferramenta de terceiro"
        if como_json:
            print(json.dumps({"erro": msg}))
        else:
            print(f"\n{msg}")
        return 1

    if not alvo:
        if not como_json:
            print("\n## um verbo por capacidade")
        for cap, verbos in sorted(porcapacidade.items()):
            nome_item = f"capacidade {cap}"
            if cap in ("(nao declarada)", "orfa"):
                v = resultado.divergente(f"{len(verbos)} verbo(s): {' '.join(verbos)}")
            else:
                cap_v = cap_cache.get(cap) or _capacidade_veredito(cap)
                cap_cache[cap] = cap_v
                if cap_v.estado == "divergente":
                    v = resultado.divergente(f"capacidade nao resolvida na Olaria: {cap_v.motivo}")
                elif cap_v.estado == "indeterminavel":
                    v = resultado.indeterminavel(cap_v.motivo)
                elif len(verbos) != 1:
                    v = resultado.divergente(f"{len(verbos)} verbos para a mesma capacidade: {' '.join(verbos)}")
                else:
                    v = resultado.conforme()
            marca = {"conforme": "ok ", "divergente": "NAO", "indeterminavel": "?? "}[v.estado]
            if not como_json:
                print(f"    {marca}  {cap:<16} {len(verbos)}  {' '.join(verbos)}")
            itens.append((nome_item, v))
    if not como_json:
        print()
    return resultado.relatorio("verbo", alvo, itens, _sha_release(), como_json=como_json,
                               extra={"avisos": avisos} if avisos else None)


# --- classe: repo -----------------------------------------------------------
# Regua de repositorio. O que o instrumento NAO faz: nao olha historico. Conformacao e para
# frente (0042, "Conformacao e para frente"), entao o alvo e `git ls-files`, nunca
# `rev-list --all`; peso de pack nao e divergencia e nao entra na conta.
# Limite declarado: render gerado so se detecta por marca no cabecalho do arquivo.
# Ferramenta que nao assina o que gera passa, e passa em silencio.

# A regua mora em bin/_lint/repo.py: constantes e predicados vem de la, e
# conferir_repo so imprime. Regra nova ou ajustada entra la, e vale para lint, pre-commit
# e conferir no mesmo commit.
from _lint.repo import (  # noqa: E402
    FORA,
    ROTULOS as ROTULOS_REPO,
    achados_de_repo,
    cabecalhos_ausentes,
    topos_nao_declarados,
)


def alvos_de_repo(alvo, staged=False):
    # No hook o alvo e o repo de onde o commit sai, e o cwd ja e a raiz dele.
    if staged:
        _, raiz, _ = sh(["git", "rev-parse", "--show-toplevel"])
        if not raiz:
            return []
        return [(os.path.basename(raiz), raiz)]
    return list(repos_de_trabalho(alvo))


def repos_de_trabalho(alvo=None):
    for nome in sorted(os.listdir(RAIZ)):
        if (alvo and nome != alvo) or nome in FORA:
            continue
        caminho = os.path.join(RAIZ, nome)
        if os.path.isdir(os.path.join(caminho, ".git")):
            yield nome, caminho


def conferir_repo(alvo, staged=False, como_json=False):
    vistos = 0
    itens = []
    for nome, raiz in alvos_de_repo(alvo, staged):
        vistos += 1
        divergiu = False
        rc_ls, out, err_ls = sh(["git", "ls-files", "-z"], cwd=raiz)
        if rc_ls != 0:
            # nao consegui listar o rastreado deste repo — "nao olhei" nunca e "nada
            # achado" (falha de leitura nao vira conforme por omissao).
            motivo_ls = f"git ls-files falhou (rc={rc_ls}): {err_ls or '(sem saida)'}"
            if not como_json:
                print(f"\n### {nome}")
                print(f"    ERRO    : {motivo_ls}")
            itens.append((nome, resultado.indeterminavel(motivo_ls)))
            continue
        arquivos = [p for p in out.split("\0") if p]
        if staged:
            # Julga so o que este commit acrescenta ou muda. Divergencia preexistente
            # do repo e assunto de `conferir repo`, nao motivo para barrar commit alheio.
            _, st, _ = sh(["git", "diff", "--cached", "--name-only",
                           "--diff-filter=ACMR", "-z"], cwd=raiz)
            sob_juizo = [p for p in st.split("\0") if p]
        else:
            sob_juizo = arquivos
        # o predicado e o de bin/_lint/repo.py; aqui so se imprime
        mudos = topos_nao_declarados(raiz, arquivos)
        sem_cabecalho = cabecalhos_ausentes(raiz, sob_juizo if staged else None)
        achados, peso = achados_de_repo(raiz, sob_juizo, arquivos)

        if not como_json:
            print(f"\n### {nome}")
            if staged:
                print(f"    commit  : {len(sob_juizo)} arquivo(s) sob juizo")
            else:
                print(f"    peso    : {peso / 1048576:.1f} MB rastreados em {len(arquivos)} arquivos")
        achados_motivo = []
        for rotulo in ("GERADO", "ACERVO", "GRANEL", "GORDO", "RENDER"):
            lista = achados[rotulo]
            if not lista:
                continue
            divergiu = True
            nomes = ", ".join(rel for rel, _ in sorted(lista, key=lambda x: -x[1])[:5])
            if len(lista) > 5:
                nomes += f", +{len(lista) - 5} outro(s)"
            achados_motivo.append(f"{rotulo}: {len(lista)} arquivo(s) — {nomes}")
            if not como_json:
                for rel, tam in sorted(lista, key=lambda x: -x[1])[:8]:
                    print(f"    {rotulo:<8}: {tam / 1048576:>7.2f} MB  {rel}")
                if len(lista) > 8:
                    soma = sum(t for _, t in lista[8:]) / 1048576
                    print(f"    {rotulo:<8}: + {len(lista) - 8} outros, {soma:.1f} MB")
        if sem_cabecalho:
            divergiu = True
            nomes_cab = ", ".join(f"{r} ({m})" for r, m in sorted(sem_cabecalho)[:3])
            if len(sem_cabecalho) > 3:
                nomes_cab += f", +{len(sem_cabecalho) - 3} outro(s)"
            achados_motivo.append(f"cabecalho de operacao ausente/incompleto: {nomes_cab}")
            if not como_json:
                for rel, motivo in sorted(sem_cabecalho):
                    print(f"    CABECALHO: {rel} — {motivo}")
                print("    documento de operacao abre declarando genero e publico,")
                print("    e nomeia a pagina de Operar: que deriva dele (ou declara que nao ha).")
        readme_ok = None
        if staged:
            if not como_json and divergiu:
                print("\n    isto nao e fonte editada a mao. Ou o arquivo tem morada")
                print("    fora do git, ou a excecao se declara em `.conferir-repo` na raiz:")
                print("        permite: <prefixo-de-caminho>   # motivo")
                print("    Passar por cima: git commit --no-verify (fica so no teu terminal).")
        else:
            if mudos is None:
                divergiu = True
                readme_ok = False
                achados_motivo.append("README ausente")
                if not como_json:
                    print("    README  : ausente — e nele que o conjunto dos diretorios de topo se declara")
            else:
                if mudos:
                    divergiu = True
                    readme_ok = False
                    achados_motivo.append(f"README desatualizado — nao declara: {' '.join(mudos)}")
                    if not como_json:
                        print(f"    TOPO    : nao declarado no README: {' '.join(mudos)}")
                else:
                    readme_ok = True
            if not como_json and not divergiu:
                print("    regua   : conforme")
        if divergiu:
            itens.append((nome, resultado.divergente("; ".join(achados_motivo))))
        else:
            itens.append((nome, resultado.conforme()))

    if alvo and vistos == 0:
        msg = f"{alvo!r} nao e clone de trabalho em {RAIZ}"
        if como_json:
            print(json.dumps({"erro": msg}))
        else:
            print(f"\n{msg}")
        return 1
    if not como_json:
        print()
    return resultado.relatorio("repo", alvo, itens, _sha_release(), como_json=como_json)


# --- classe: commit ---------------------------------------------------------
# O elo item<->commit do DORA.
#
# A REGUA NAO MORA AQUI, e nem no hook: mora no rastreador. Este codigo NAO tem copia do
# formato da citacao nem da nocao de "item fechado" — ele manda a mensagem para
# `POST /commits/conferir` e imprime o veredito. Gate e conferencia que leem reguas
# diferentes divergem em silencio no primeiro ajuste que so um dos dois receber, e a
# convencao de citacao e do produto, nao do harness.
#
# QUATRO LIMITES DECLARADOS, e cada um custou uma medicao:
#
#   1. OPT-IN POR REPO, por `.conferir-commit` na raiz — mesmo padrao do `.conferir-repo`.
#      `core.hooksPath` aponta um DIRETORIO: um arquivo novo em `hooks/` liga o gate no
#      mesmo instante em todos os clones e worktrees que apontam para la (20, medidos), sem
#      aviso e sem rollout. Repo sem o arquivo sai 0 e calado.
#
#   2. FAIL-OPEN COM AVISO quando o rastreador nao responde, seguindo o precedente escrito
#      no `pre-commit` para `conferir` ausente ("commit segue sem gate", exit 0). O motivo
#      e medido: `deploy rastreador down` e ato de ROTINA declarado no registro de stacks
#      (`"critico": false`), e fail-closed transformaria manutencao normal de qualquer
#      cadeira em parada da casa — com `--no-verify` como saida obvia, que desligaria
#      JUNTO o `conferir repo --staged` que hoje funciona.
#      O custo do fail-open tambem e declarado: a serie do DORA fica com buracos nas
#      janelas em que a API esteve fora, e buraco de serie nao se ve depois.
#
#   3. AUSENCIA DE ID NAO RECUSA. A F9 enumera dois predicados de recusa — id inexistente
#      e id de item fechado — e nao ha terceiro. Medido: 332 dos 400 commits do harness
#      desde 01/08 nao citam id nenhum. Gate que reprova o que ja estava la vira
#      `--no-verify` por habito, e ai nao gateia mais nada.
#
#   4. NAO PASSA POR resultado.relatorio()/itens. A regra geral —
#      "nao consegui olhar" nunca sai conforme — vale aqui tambem, mas o EXIT desta
#      classe e contrato do hook commit-msg AO VIVO (git decide bloquear o commit pelo
#      exit, nao por relatorio humano de `release conferir`). Trocar o exit do
#      fail-open de 0 para 5 reabriria o limite 2 como fail-closed e travaria commit
#      normal toda vez que o rastreador cair — por isso o exit continua 0/1/2 de
#      sempre. O que muda: cada desfecho real (ok, recusa, sem-gate) tambem monta um
#      resultado.Veredito e o expoe em `veredito` no --json, para o vocabulario de 3
#      estados ficar consistente com as demais classes sem tocar o contrato do hook.
#      Excecao documentada no molde de CLASSES_ABERTAS, so que por exit-code em vez
#      de por implementacao ausente.
#
# Limite que vale repetir, porque nenhuma metrica construida sobre este gate pode ignora-lo:
# hook e local, `git commit --no-verify` passa por cima e nao ha gate no push do forge.
# Isto mede quem nao burlou; nao mede a casa.

# O opt-in e a pergunta ao rastreador moram em bin/_lint/commit.py: o hook
# commit-msg, `lint commit` e esta classe leem de la. Nome no modulo para o teste poder
# trocar a pergunta por stub.
from _lint.commit import (  # noqa: E402
    BASE_RASTREADOR,
    DECLARACAO_DE_COMMIT,
    TIMEOUT_RASTREADOR,
    declaracao_de_commit,
    pergunta_ao_rastreador,
)


def conferir_commit(alvo, como_json=False):
    if not alvo:
        if como_json:
            print(json.dumps({"erro": "uso: conferir commit <arquivo-da-mensagem>|-"}))
            return 2
        uso("commit exige o caminho do arquivo da mensagem (ou `-` para stdin)")

    _, raiz, _ = sh(["git", "rev-parse", "--show-toplevel"])
    if not raiz:
        msg = "fora de um repositorio git: nao ha mensagem de commit para julgar"
        if como_json:
            print(json.dumps({"erro": msg}))
        else:
            print(f"erro: {msg}", file=sys.stderr)
        return 2

    decl = declaracao_de_commit(raiz)
    if decl is None:
        # Nao e conformidade: e ausencia de opt-in, e se declara como tal.
        if como_json:
            print(json.dumps({
                "resultado": "nao-declarado",
                "repo": os.path.basename(raiz),
                "motivo": f"{DECLARACAO_DE_COMMIT} nao existe na raiz — este repo nao pediu o gate",
            }))
        return 0

    try:
        if alvo == "-":
            mensagem = sys.stdin.read()
        else:
            with open(alvo, encoding="utf-8", errors="replace") as f:
                mensagem = f.read()
    except OSError as e:
        msg = f"nao consegui ler a mensagem em {alvo!r}: {e}"
        if como_json:
            print(json.dumps({"erro": msg}))
        else:
            print(f"erro: {msg}", file=sys.stderr)
        return 2

    veredito, erro = pergunta_ao_rastreador(decl["base"], mensagem, decl["timeout"])
    if veredito is None:
        # FAIL-OPEN, com aviso. Ver o limite 2 (e o limite 4) no cabecalho desta classe:
        # o Veredito interno vira indeterminavel — nao consegui olhar nunca e conforme
        # o exit SEGUE 0 de proposito, nao o 5 de resultado.relatorio().
        v = resultado.indeterminavel(erro)
        if como_json:
            print(json.dumps({"resultado": "sem-gate", "motivo": erro, "veredito": v.dict()}))
        else:
            print(f"conferir commit: {erro} — commit segue sem gate de id.", file=sys.stderr)
        return 0

    recusas = veredito.get("recusas") or []
    avisos = veredito.get("avisos") or []
    # Veredito interno so para o vocabulario de 3 estados no --json (limite 4 no
    # cabecalho); o exit continua vindo de `recusas`, nao de resultado.relatorio().
    if recusas:
        motivo_v = "; ".join(r.get("texto") or f"item {r.get('id')}" for r in recusas)
        v = resultado.divergente(motivo_v)
    else:
        v = resultado.conforme()
    if como_json:
        print(json.dumps({
            "resultado": "divergente" if recusas else "ok",
            "repo": os.path.basename(raiz),
            "base": decl["base"],
            "ids": veredito.get("ids") or [],
            "recusas": recusas,
            "avisos": avisos,
            "veredito": v.dict(),
        }, ensure_ascii=False))
    else:
        for a in avisos:
            print(f"conferir commit: aviso — {a.get('texto', a)}", file=sys.stderr)
        if recusas:
            print("\ncommit: a mensagem cita id que o rastreador recusa.\n", file=sys.stderr)
            for r in recusas:
                print(f"    RECUSA  item {r.get('id')} — {r.get('texto')}", file=sys.stderr)
            print("\n    a citacao no commit e o elo item<->deploy do", file=sys.stderr)
            print("    DORA, e ela so vale se o id existir e o item estiver aberto. Ou corrija", file=sys.stderr)
            print("    o trailer `Item: <id>` no rodape da mensagem, ou tire-o: mensagem sem", file=sys.stderr)
            print("    citacao NAO e recusada.", file=sys.stderr)
            print("    Passar por cima: git commit --no-verify (fica so no teu terminal).\n", file=sys.stderr)
    return 1 if recusas else 0


# --- despacho ---------------------------------------------------------------


# --- classe: skill ----------------------------------------------------------

HARNESS = os.environ.get("PF_HARNESS_DIR", os.path.join(RAIZ, "platafirma-harness"))




# --- arranque em cwd: ponteiro, nunca copia ---------------------------------
# Regua de gestao-estrategica, escrita em abertura/arranque.md. Aqui so
# o mecanismo. Existe porque regua descritiva nao dispara: foi copia por habito
# que produziu as 27 worktrees divergentes, e nada impedia a proxima de recomecar
# a serie sem ninguem medir quando recomecou.
# A regua (ponteiro, sinais de copia, o que fica fora) mora em bin/_lint/arranque.py
# aqui fica so o percurso de ~/AI e a impressao.
from _lint.arranque import (  # noqa: E402
    FORA_DA_REGUA,
    PONTEIRO_ARRANQUE,
    SINAIS_ARRANQUE,
    julgar_arranque,
)

# INSTANCIA EFEMERA, nao produtor (#23, espelho do 708cb3d que curou `conferir superficie`).
# `fitas/*/CLAUDE.md` e reescrito por `bin/chat:claude_md_da_fita` a cada giro, nao e
# rastreado, e o veredito dele oscilava com quantas fitas existiam no disco — media o
# passado (um cwd de ontem), nao quem decide o texto de toda fita futura. Sai do veredito
# e vira OBSERVACAO de deriva. O produtor e medido a parte, por nome.
INSTANCIA_EFEMERA = ("fitas",)
# O produtor das fitas: funcao que gera o CLAUDE.md. Nao se le por AST (e f-string, nao
# dict literal); declara-se por nome, como superficie declara `codigo`/`arquivo-rastreado`.
PRODUTOR_FITA = "platafirma-harness/bin/chat:claude_md_da_fita"


def _claude_mds(raiz=None, incluir_efemero=False):
    """CLAUDE.md sob ~/AI, ate 2 niveis. Nao segue link e nao entra em .git.

    Por padrao devolve so o PRODUTOR — o CLAUDE.md rastreado, um por repo (#23). A
    instancia efemera (`fitas/*`) so entra com `incluir_efemero=True`, e ai como
    observacao de deriva, nunca como veredito."""
    raiz = raiz or os.path.expanduser("~/AI")
    achados = []
    for topo in sorted(os.listdir(raiz)):
        if topo.startswith(".") or topo in FORA_DA_REGUA:
            continue
        if topo in INSTANCIA_EFEMERA and not incluir_efemero:
            continue
        base = os.path.join(raiz, topo)
        if not os.path.isdir(base) or os.path.islink(base):
            continue
        for cand in (os.path.join(base, "CLAUDE.md"),):
            if os.path.isfile(cand):
                achados.append(cand)
        for sub in sorted(os.listdir(base)):
            if sub.startswith("."):
                continue
            cand = os.path.join(base, sub, "CLAUDE.md")
            if os.path.isfile(cand) and not os.path.islink(os.path.join(base, sub)):
                achados.append(cand)
    return achados


def _julga_arranque(texto):
    """`aponta` . `copia` . `sem-arranque`. Apontar vence: arquivo que aponta e
    ainda explica algo do proprio cwd nao e copia — a copia e a que substitui."""
    return julgar_arranque(texto)


def _rastreado_em(caminho):
    """Branch que rastreia o arquivo, ou None. Copia em arquivo rastreado nao se
    conserta escrevendo no cwd: o proximo checkout desfaz. Conserta-se no branch."""
    d, nome = os.path.dirname(caminho), os.path.basename(caminho)
    rc, _, _ = sh(["git", "-C", d, "ls-files", "--error-unmatch", nome])
    if rc != 0:
        return None
    rc, out, _ = sh(["git", "-C", d, "rev-parse", "--abbrev-ref", "HEAD"])
    return (out.strip() or "?") if rc == 0 else "?"


def conferir_arranque(alvo=None, staged=False, como_json=False):
    """Texto de arranque em cwd: ponteiro para a peca, nunca copia dela.

    Nao julga a REDACAO do arranque — isso e da dona do texto. Julga uma coisa
    so: o cwd repete o bloco em redacao propria onde deveria haver o ponteiro.
    """
    if staged:
        rc, saida, _ = sh(["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"])
        if rc != 0:
            print(json.dumps({"erro": "git diff --cached falhou"}) if como_json
                  else "git diff --cached falhou")
            return 1
        rc2, topo, _ = sh(["git", "rev-parse", "--show-toplevel"])
        base = topo.strip() if rc2 == 0 else os.getcwd()
        alvos = [os.path.join(base, n) for n in saida.split("\n")
                 if n.strip().endswith("CLAUDE.md") and os.path.isfile(os.path.join(base, n))]
    else:
        alvos = _claude_mds()
        if alvo:
            alvos = [c for c in alvos if alvo in c]
            if not alvos:
                msg = f"nenhum CLAUDE.md sob ~/AI casa com {alvo!r}"
                print(json.dumps({"erro": msg}, ensure_ascii=False) if como_json else msg)
                return 2

    linhas, copias, itens = [], [], []
    for c in alvos:
        rel = os.path.relpath(c, os.path.expanduser("~/AI"))
        try:
            with open(c, encoding="utf-8", errors="replace") as f:
                texto = f.read()
        except OSError as e:
            # nao conseguir ler o CLAUDE.md e indeterminavel, nunca
            # ausencia silenciosa — sumir da lista mascararia a falha de olhar.
            if not como_json:
                print(f"  NAO CONSEGUI LER: {rel} — {e}")
            itens.append((rel, resultado.indeterminavel(f"nao consegui ler o arquivo: {e}")))
            continue
        veredito, n = _julga_arranque(texto)
        item = {"arquivo": rel, "veredito": veredito, "sinais": n}
        if veredito == "copia":
            item["rastreado_em"] = _rastreado_em(c)
            copias.append(item)
            itens.append((rel, resultado.divergente(
                f"bloco proprio, sem apontar ({n} sinais)"
                + (f" — rastreado em {item['rastreado_em']}" if item["rastreado_em"] else " — nao rastreado"))))
        else:
            itens.append((rel, resultado.conforme()))
        linhas.append(item)

    # OBSERVACAO de deriva (nao veredito): a instancia efemera das fitas. So no passe amplo
    # (sem alvo, sem --staged). Fita cujo CLAUDE.md nao aponta e sinal de que o produtor
    # `bin/chat:claude_md_da_fita` derivou, ou de um cwd de giro antigo — nao muda veredito.
    deriva = []
    if not staged and not alvo:
        for c2 in _claude_mds(incluir_efemero=True):
            rel2 = os.path.relpath(c2, os.path.expanduser("~/AI"))
            if rel2.split(os.sep)[0] not in INSTANCIA_EFEMERA:
                continue
            try:
                with open(c2, encoding="utf-8", errors="replace") as f:
                    v2, n2 = _julga_arranque(f.read())
            except OSError:
                continue
            if v2 != "aponta":
                deriva.append({"arquivo": rel2, "veredito": v2, "sinais": n2})

    if not como_json:
        print(f"arranque em cwd (ponteiro: {PONTEIRO_ARRANQUE})")
        print(f"  medidos                          : {len(linhas)}")
        for e in ("aponta", "sem-arranque"):
            print(f"  {e:<33}: {sum(1 for x in linhas if x['veredito'] == e)}")
        print(f"  COPIA (bloco proprio, sem apontar): {len(copias)}")
        for x in copias:
            onde = f"rastreado em {x['rastreado_em']}" if x["rastreado_em"] else "nao rastreado"
            print(f"      {x['arquivo']} — {onde}")
        if copias:
            print("  conserto: trocar o bloco pelo ponteiro. Onde e rastreado, o conserto e")
            print("            commit no branch — escrever no cwd o proximo checkout desfaz.")
        if not staged and not alvo:
            print("  --- observacao (nao entra no veredito) ---")
            print(f"  produtor das fitas               : {PRODUTOR_FITA}")
            if deriva:
                print(f"  fitas DERIVADAS do produtor      : {len(deriva)}")
                for x in deriva:
                    print(f"      {x['arquivo']} — {x['veredito']} ({x['sinais']} sinais)")
            else:
                print("  fitas derivadas do produtor      : 0 (todas apontam)")
        print()
    return resultado.relatorio("arranque", alvo, itens, _sha_release(), como_json=como_json)


def _canonico_da_cadeira(cadeira):
    """`TI` -> `claudinho-TI`. Fonte: a linha 1 da persona, a mesma que o montador
    e o `descansar` leem. Sem persona legivel, devolve o que veio."""
    if not cadeira:
        return cadeira
    if cadeira.startswith(("claudinho-", "claudinha-")):
        return cadeira
    caminho = os.path.join(HARNESS, "personas", f"persona-{cadeira}.md")
    try:
        with open(caminho, encoding="utf-8") as f:
            primeira = f.readline()
    except OSError:
        return cadeira
    m = re.search(r"\b(claudinh[oa]-[\w-]+)", primeira)
    return m.group(1) if m else cadeira




# CARD #165. `agy` (Antigravity CLI; superficie retirada no #3117) era a unica cujo conector
# escrevemos NOS e le um CLI de TERCEIRO — o schema dele nao e o nosso, e chave
# desconhecida ele descarta CALADA (nem sobe o servidor, nem loga erro). O achado
# que originou o card: `httpUrl` (chave do gemini-cli) no lugar de `serverUrl`
# (schema do Antigravity CLI) ficou dois dias sem ninguem notar porque a checagem
# estrutural — o conector EXISTE no dict, com o nome certo — nao prova que o
# CLIENTE consegue le-lo. So bater no endpoint prova.
#
# POR ISSO A MEDIDA E `initialize`, NUNCA LER mcp_config.json: o arquivo bem
# formado com a chave errada e EXATAMENTE o que passou calado da ultima vez. Um
# `initialize` (handshake MCP, sem tocar tool nenhuma) DE DENTRO DO CONTEINER
# distingue 200 (conectou) de 401/timeout/conexao recusada sem ambiguidade.
_MCP_INITIALIZE = json.dumps({
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
               "clientInfo": {"name": "conferir", "version": "0"}},
})


def _verifica_endpoint_mcp(container, url):
    """(codigo_http | None, erro | None). `docker exec` porque a porta da ponte
    nao e publicada no host (`docker inspect` confirma: só existe na rede do
    contêiner) — bater nela de fora nem é possível, teria de ser sempre daqui."""
    try:
        p = subprocess.run(
            ["docker", "exec", container, "curl", "-s", "-o", "/dev/null",
             "-w", "%{http_code}", "--max-time", "10", "-X", "POST", url,
             "-H", "Content-Type: application/json",
             "-H", "Accept: application/json, text/event-stream",
             "-d", _MCP_INITIALIZE],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"{type(e).__name__}: {e}"
    if p.returncode != 0:
        return None, (p.stderr or p.stdout or f"docker exec saiu {p.returncode}").strip()[:200]
    codigo = (p.stdout or "").strip()
    return (codigo, None) if codigo else (None, "sem resposta")


def conferir_superficie(alvo=None, staged=False, como_json=False):
    """Equalizacao das superficies: mesmo comportamento, mesmos conectores.

    Julga tres coisas, e nenhuma delas e opiniao:
      1. superficie verificavel do host cujo `.mcp.json` NAO serve os conectores
         que ela declara — meio prometido e nao servido;
      2. capacidade declarada como `nas_tres` cujo meio cita tool que nenhum
         conector serve — capacidade sem meio em lugar nenhum;
      3. texto que a fita carrega citando tool que NENHUM conector da fita serve.

    O (3) e o gate: depois de 15/08 as tools do MCP existem na fita, entao citar
    `run_command` deixou de ser quebra. Quebra agora e citar o que nao existe em
    conector nenhum — inclusive tool que um dia saia do servidor.

    claude.ai nao e verificavel daqui, e isso sai declarado — nao confundir
    "nao medido" com "em dia".
    """
    registro = os.path.join(HARNESS, "registro", "superficies.json")  # dado em registro/
    try:
        with open(registro, encoding="utf-8") as f:
            reg = json.load(f)
    except (OSError, ValueError) as e:
        # registro ilegivel e "nao consegui olhar", nao divergencia —
        # antes saia exit 1 (mesmo peso de achado real); agora e indeterminavel.
        msg = f"registro de superficies ilegivel ({registro}): {e}"
        if not como_json:
            print(msg)
        itens = [("registro de superficies", resultado.indeterminavel(msg))]
        return resultado.relatorio("superficie", alvo, itens, _sha_release(), como_json=como_json)

    conectores = reg.get("conectores", {})
    servidas = {t for c in conectores.values() for t in c.get("serve", [])}
    # Conhecidas = servidas hoje + aposentadas. Sao as unicas que o gate sabe
    # julgar; nome que nunca esteve no registro passa, e isso esta declarado.
    conhecidas = servidas | set(reg.get("aposentadas", {}).get("nomes", []))
    padrao = re.compile(r"\bmcp__[\w-]+__(\w+)\b|\b(" +
                        "|".join(re.escape(t) for t in sorted(conhecidas)) + r")\b")

    nao_servidos, sem_meio, quebradas = [], [], []

    # 1. o meio prometido esta mesmo servido na superficie
    #
    # ZERO INSTANCIA NAO E DIVERGENCIA. Superficie de worktree so existe no host
    # enquanto ha worktree aberta; limpas as worktrees, nao ha `.mcp.json` a ler e
    # o conjunto de conectores achados vem vazio — o que, sem esta guarda, era
    # relatado como "falta claudinho-mcp" e reprovava o commit de QUALQUER
    # cadeira.
    # Superficie sem instancia viva sai como NAO MEDIDA, com o motivo, porque nao
    # medido nao e em dia — e tambem nao e defeito.
    # PRODUTOR, NAO INSTANCIA. Quem escreve o `.mcp.json` de cada superficie e o
    # que se mede; cwd vivo e amostra do passado. Ler os wt-*/.mcp.json era ler N
    # copias do MESMO arquivo rastreado no repo — tautologia cujo veredito
    # dependia de quantas worktrees existiam no momento. Zero worktree fazia o
    # gate acusar "falta claudinho-mcp" e reprovar o commit de toda cadeira.
    sem_produtor = []
    for nome, sup in reg.get("superficies", {}).items():
        if not sup.get("verificavel_do_host"):
            continue
        exigidos = set(sup.get("conectores", []))
        prod = sup.get("produtor")
        if not prod:
            sem_produtor.append(nome)
            continue
        produzidos, erro = _conectores_do_produtor(prod)
        if erro:
            nao_servidos.append((nome, f"produtor ilegivel: {erro}"))
            continue
        for falta in sorted(exigidos - produzidos):
            nao_servidos.append((nome, falta))

    # 1b. ENDPOINT de verdade — so pra superficie que declara `verificacao.modo:
    # endpoint` (hoje so `agy`, #165). As outras seguem so com a checagem
    # estrutural do produtor: e um CLI nosso lendo arquivo nosso, e ai a checagem
    # estrutural ja bastava antes do #165 e continua bastando.
    endpoints_falhos = []
    for nome, sup in reg.get("superficies", {}).items():
        verif = sup.get("verificacao")
        if not verif or verif.get("modo") != "endpoint":
            continue
        container = verif.get("via")
        for cnome in sup.get("conectores", []):
            url = conectores.get(cnome, {}).get("url")
            if not url:
                endpoints_falhos.append((nome, cnome, "sem url declarada em `conectores`"))
                continue
            codigo, erro = _verifica_endpoint_mcp(container, url)
            if erro:
                endpoints_falhos.append((nome, cnome, f"nao respondeu: {erro}"))
            elif codigo != "200":
                endpoints_falhos.append((nome, cnome, f"initialize devolveu {codigo}"))

    # 2. capacidade cujo meio cita tool que conector nenhum serve
    for cap, dado in reg.get("capacidades", {}).items():
        for m in re.finditer(r"\b(\w+)\b", dado.get("meio", "")):
            t = m.group(1)
            if t in servidas or t.islower() is False:
                continue
        alvo_tools = [t for t in re.findall(r"\b\w+\b", dado.get("meio", ""))
                      if t.endswith("_search") or t in servidas]
        if dado.get("nas_tres") and not alvo_tools and "verbo" not in dado.get("meio", ""):
            sem_meio.append(cap)

    # 3. texto da fita citando tool fora de todo conector
    if staged:
        quebradas = _quebradas_no_staged(padrao, servidas)
    else:
        for caminho in _texto_da_fita():
            try:
                with open(caminho, encoding="utf-8", errors="replace") as f:
                    linhas = f.read().split("\n")
            except OSError:
                continue
            for n, linha in enumerate(linhas, 1):
                for t in _tools_citadas(linha, padrao):
                    if t not in servidas:
                        quebradas.append((os.path.relpath(caminho, HARNESS), n, t))

    # Superficie que o host nao ve sai NOMEADA, do registro — nao hardcoded. Foi
    # registro com tres de quatro que deixou `code-seco` fora da conta enquanto o
    # veredito dizia "em dia": nao medido nao e em dia, e o que nao consta some.
    #
    # "nao medido" vira item indeterminavel — nunca conforme, nunca
    # omitido do veredito completo (antes so aparecia em texto/JSON informativo
    # e nunca pesava no exit, nem mesmo avulso).
    nao_medido_itens = [(n, d.get("porque", "sem motivo declarado"))
                         for n, d in sorted(reg.get("superficies", {}).items())
                         if not d.get("verificavel_do_host")]
    nao_medido = [f"{n} — {motivo}" for n, motivo in nao_medido_itens]

    # GATE DE COMMIT vs SAUDE DE HOST. So `quebradas` e incremental:
    # linhas ADICIONADAS pelo commit em curso. `nao_servidos/sem_meio/sem_produtor/
    # endpoints_falhos` sao sempre recalculados sobre o host vivo — passivo herdado,
    # alheio ao commit. Sob --staged o gate julga SO o que o commit acrescenta; a
    # saude de host segue computada e exibida, como OBSERVACAO, mas nao trava. Sem
    # --staged (rodado avulso), tudo trava como antes. Cumpre a promessa do hook
    # ("passivo herdado nao trava a casa") sem cegar `conferir superficie` avulso.
    #
    # a trava agora vem do veredito agregado de `itens`
    # (resultado.agrega). nao_servidos/endpoints_falhos/sem_produtor/sem_meio e
    # nao_medido_itens sao TAMBEM passivo de host que o commit em curso nao
    # criou (claude.ai, p.ex., e permanentemente "nao medido") — por isso, como
    # o passivo ja fazia, SO entram em `itens` quando staged=False. Sob --staged
    # seguem impressos como observacao (obs.), exatamente como antes; so deixam
    # de pesar no exit. Isto e deliberado, nao descuido: hooks/pre-commit chama
    # `"$CONFERIR" superficie --staged || exit 1` sem distinguir exit 1 (achado
    # real) de exit 5 (nao consegui medir) — se nao_medido entrasse em `itens`
    # incondicionalmente, todo commit travaria pra sempre, porque claude.ai
    # nunca vira "medido do host". `quebradas`, que E o alvo incremental do
    # commit, continua fora deste condicional e sempre entra em `itens`.
    itens = []
    if not staged:
        if nao_servidos or endpoints_falhos or sem_produtor or sem_meio:
            for s_, c in nao_servidos:
                motivo = (c if c.startswith("produtor ilegivel")
                          else f"conector prometido nao servido: {c}")
                itens.append((s_, resultado.divergente(motivo)))
            for s_, c, m in endpoints_falhos:
                itens.append((f"{s_}.{c}", resultado.divergente(f"endpoint nao conectou: {m}")))
            for n_ in sem_produtor:
                itens.append((n_, resultado.divergente(
                    "superficie verificavel do host e ninguem declara quem escreve o .mcp.json")))
            for c in sem_meio:
                itens.append((c, resultado.divergente(
                    "capacidade nas_tres sem meio (tool) servido por conector nenhum")))
        else:
            itens.append(("conectores dos produtores declarados", resultado.conforme()))
        for n_, motivo in nao_medido_itens:
            itens.append((n_, resultado.indeterminavel(motivo)))
    if quebradas:
        for a, n, t in quebradas:
            itens.append((f"{a}:{n}", resultado.divergente(f"tool fora de todo conector: {t}")))
    else:
        itens.append(("tool citada fora de todo conector", resultado.conforme()))

    if como_json:
        # o detalhe rico (modo_gate) some do --json: o
        # contrato agora e o mesmo de toda classe `conferir` (ancora + itens); o
        # motivo de cada item carrega o que antes ia em chave propria.
        return resultado.relatorio("superficie", alvo, itens, _sha_release(), como_json=True)

    sups = " . ".join(sorted(reg.get("superficies", {})))
    obs = " (obs.)" if staged else ""
    print(f"superficies: {sups}")
    if staged:
        print("  modo: --staged — gate julga so o commit; saude de host nao trava")
    print(f"  conector prometido e nao servido{obs}: {len(nao_servidos)}")
    for s_, c in nao_servidos:
        print(f"      {s_} — falta {c}")
    print(f"  endpoint declarado e nao conectou{obs}: {len(endpoints_falhos)}")
    for s_, c, m in endpoints_falhos:
        print(f"      {s_}.{c} — {m}")
    print(f"  superficie sem produtor declarado{obs}: {len(sem_produtor)}")
    for n_ in sem_produtor:
        print(f"      {n_} — verificavel e ninguem declara quem escreve o .mcp.json")
    print(f"  capacidade sem meio{obs}              : {len(sem_meio)}")
    for c in sem_meio:
        print(f"      {c}")
    print(f"  tool fora de todo conector       : {len(quebradas)}")
    porarq = {}
    for a, n, t in quebradas:
        porarq.setdefault(a, []).append(t)
    for a in sorted(porarq):
        print(f"      {a}: {', '.join(sorted(set(porarq[a])))}")
    print(f"  NAO MEDIDO do host               : {len(nao_medido)}")
    for x in nao_medido:
        print(f"      {x.split(' — ')[0]} — {x.split(' — ', 1)[1][:96]}")
    print()
    return resultado.relatorio("superficie", alvo, itens, _sha_release(), como_json=False)


def _obtem_descricao_servida_mcp(url=None, token=None):
    """(descricao_ou_none, erro_ou_none). Consulta o servidor MCP em runtime."""
    url = url or os.environ.get("OPS_MCP_URL", "http://127.0.0.1:8010/mcp")
    # So o JWT do realm entra na porta (#3272): sem `token` a sonda segue sem Authorization e
    # recebe 401, que volta como erro declarado abaixo, nao como descricao vazia.

    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    init_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "conferir", "version": "0"},
        },
    }
    req = urllib.request.Request(url, data=json.dumps(init_payload).encode("utf-8"), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            sess_id = r.headers.get("mcp-session-id")
    except urllib.error.HTTPError as e:
        return None, f"MCP initialize devolveu HTTP {e.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return None, f"servidor MCP em {url} não respondeu ({e})"

    if sess_id:
        headers["mcp-session-id"] = sess_id

    init_notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    try:
        req_notif = urllib.request.Request(url, data=json.dumps(init_notif).encode("utf-8"), headers=headers)
        with urllib.request.urlopen(req_notif, timeout=3):
            pass
    except Exception:
        pass

    list_payload = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    req_list = urllib.request.Request(url, data=json.dumps(list_payload).encode("utf-8"), headers=headers)
    try:
        with urllib.request.urlopen(req_list, timeout=5) as r:
            corpo = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return None, f"tools/list devolveu HTTP {e.code}"
    except Exception as e:
        return None, f"falha ao listar tools no MCP: {e}"

    dados_json = None
    for linha in corpo.splitlines():
        if linha.startswith("data:"):
            try:
                dados_json = json.loads(linha[5:].strip())
                break
            except ValueError:
                pass
    if dados_json is None:
        try:
            dados_json = json.loads(corpo)
        except ValueError:
            return None, f"resposta de tools/list não é JSON válido: {corpo[:100]}"

    tools = dados_json.get("result", {}).get("tools", [])
    for t in tools:
        if t.get("name") == "recuperar":
            return t.get("description", ""), None

    return None, f"tool 'recuperar' não encontrada entre as tools servidas por {url}"


def _extrai_slugs_de_descricao(texto: str) -> set[str]:
    slugs = set()
    for linha in texto.splitlines():
        m = re.match(r"^\s*-\s*([a-z0-9_-]+)\s*(?:\((?:exata|semantica)\))?:", linha)
        if m:
            slugs.add(m.group(1).lower())
    return slugs


def _fontes_da_tabela_catalogo(caminho_catalogo=None):
    if caminho_catalogo is None:
        cand1 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "catalogo-de-fontes.md")
        cand2 = os.path.join(HARNESS, "docs", "catalogo-de-fontes.md")
        caminho = cand1 if os.path.isfile(cand1) else cand2
    else:
        caminho = caminho_catalogo

    if not os.path.isfile(caminho):
        return set(), f"arquivo {caminho} não existe"
    try:
        texto = open(caminho, encoding="utf-8").read()
    except OSError as e:
        return set(), f"não consegui ler {caminho}: {e}"

    linhas = texto.splitlines()
    inicio = -1
    for idx, l in enumerate(linhas):
        if re.match(r"^##\s+Fontes da plataforma", l.strip()):
            inicio = idx
            break
    if inicio == -1:
        return set(), "seção '## Fontes da plataforma' não encontrada no catálogo"

    tabela = []
    for idx in range(inicio + 1, len(linhas)):
        l = linhas[idx]
        if l.startswith("## ") and not l.strip().startswith("## Fontes da plataforma"):
            break
        if l.strip().startswith("|"):
            tabela.append(l.strip())

    if not tabela or len(tabela) < 2:
        return set(), "tabela de fontes no catálogo está vazia"

    dados = []
    for l in tabela[1:]:
        celulas = [c.strip() for c in l.strip("|").split("|")]
        if all(re.match(r"^:?-+:?$", c) for c in celulas if c):
            continue
        dados.append(celulas)

    if not dados:
        return set(), "tabela de fontes no catálogo está vazia"

    slugs = set()
    for celulas in dados:
        if not celulas or not celulas[0]:
            continue
        raw = celulas[0]
        slug = raw.split("·")[0].split("(")[0].split()[0].strip().lower().replace("`", "")
        if slug:
            slugs.add(slug)

    if not slugs:
        return set(), "tabela de fontes no catálogo está vazia"

    return slugs, None


def conferir_superficie_descricao(alvo=None, como_json=False, caminho_catalogo=None, mcp_url=None, descricao_fornecida=None):
    """Caso 1 de conferir superficie: descrição de roteamento servida em runtime × tabela de fontes do índice."""
    slugs_indice, motivo_tabela = _fontes_da_tabela_catalogo(caminho_catalogo)
    if motivo_tabela:
        # nao ler a tabela do catalogo e "nao consegui olhar" — nunca
        # sucesso silencioso; antes saia exit 0 tanto em texto quanto --json.
        if not como_json:
            print("superficie (caso descricao):")
            print(f"  NAO MEDIDO: {motivo_tabela}")
        itens = [("tabela de fontes do catalogo", resultado.indeterminavel(motivo_tabela))]
        return resultado.relatorio("superficie", alvo, itens, _sha_release(), como_json=como_json)

    if descricao_fornecida is not None:
        desc_servida, err_servido = descricao_fornecida, None
    else:
        desc_servida, err_servido = _obtem_descricao_servida_mcp(url=mcp_url)

    if err_servido:
        # idem: MCP fora do ar e "nao consegui olhar", nunca "em dia" (exit 0).
        if not como_json:
            print("superficie (caso descricao):")
            print(f"  NAO MEDIDO: {err_servido}")
        itens = [("descricao servida pelo MCP", resultado.indeterminavel(err_servido))]
        return resultado.relatorio("superficie", alvo, itens, _sha_release(), como_json=como_json)

    slugs_servidos = _extrai_slugs_de_descricao(desc_servida)
    so_no_indice = sorted(slugs_indice - slugs_servidos)
    so_no_servido = sorted(slugs_servidos - slugs_indice)
    ok = (slugs_indice == slugs_servidos) and bool(slugs_indice)

    if not como_json:
        print("superficie (caso descricao):")
        print(f"  fontes no índice : {len(slugs_indice)} ({', '.join(sorted(slugs_indice))})")
        print(f"  fontes no servido: {len(slugs_servidos)} ({', '.join(sorted(slugs_servidos))})")
        if so_no_indice:
            print(f"  SÓ NO ÍNDICE     : {len(so_no_indice)} ({', '.join(so_no_indice)})")
        else:
            print("  só no índice     : 0")
        if so_no_servido:
            print(f"  SÓ NO SERVIDO    : {len(so_no_servido)} ({', '.join(so_no_servido)})")
        else:
            print("  só no servido    : 0")

    if ok:
        itens = [("descricao × indice de fontes", resultado.conforme())]
    else:
        partes = []
        if so_no_indice:
            partes.append(f"só no índice: {', '.join(so_no_indice)}")
        if so_no_servido:
            partes.append(f"só no servido: {', '.join(so_no_servido)}")
        if not slugs_indice:
            partes.append("índice de fontes vazio")
        itens = [("descricao × indice de fontes",
                  resultado.divergente("; ".join(partes) or "descricao servida diverge do indice"))]
    return resultado.relatorio("superficie", alvo, itens, _sha_release(), como_json=como_json)


def conferir_skill(nome, servido=None, como_json=False):
    """Compara o blob carimbado no arquivo servido com o blob da fonte.

    A travessia ate o claude.ai e manual e nao deixa registro do lado do host: o
    carimbo prova de onde a copia veio, nao que ela subiu. Sem --servido, imprime
    o blob da fonte e onde ler o carimbo — ausencia de dado, nao conformidade.
    """
    if not nome:
        if como_json:
            print(json.dumps({"erro": "uso: conferir skill <nome> [--servido <blob>]"}))
        else:
            rc, out, _ = sh(["ls", os.path.join(HARNESS, "skills")])
            print("skills na fonte:", " ".join(out.split()) if rc == 0 else "(nenhuma)")
            print("uso: conferir skill <nome> [--servido <blob>]")
        return 2

    caminho = f"skills/{nome}/SKILL.md"
    rc, fonte, err = sh(["git", "-C", HARNESS, "rev-parse", f"HEAD:{caminho}"])
    if rc != 0:
        msg = f"skill {nome!r} nao existe na fonte ({caminho}): {err}"
        if como_json:
            print(json.dumps({"erro": msg}))
        else:
            print(msg)
        return 1

    if not como_json:
        print(f"skill: {nome}")
        print(f"  fonte   : {fonte}  ({caminho} em HEAD do harness)")
    if not servido:
        detalhe = ("servido nao informado — ler o campo `origem:` do front-matter em "
                    "/mnt/skills/user/<nome>/SKILL.md e repassar em --servido")
        if not como_json:
            print("  servido : NAO INFORMADO — ler o campo `origem:` do front-matter em")
            print("            /mnt/skills/user/<nome>/SKILL.md e repassar em --servido.")
        itens = [(nome, resultado.indeterminavel(detalhe))]
        return resultado.relatorio("skill", nome, itens, _sha_release(), como_json=como_json)

    servido = servido.strip()
    curto = servido[:12]
    if not como_json:
        print(f"  servido : {curto}")
    if fonte.startswith(servido) or servido.startswith(fonte[:12]):
        itens = [(nome, resultado.conforme())]
        return resultado.relatorio("skill", nome, itens, _sha_release(), como_json=como_json)

    # O carimbo grava o hash do BLOB, nao o do commit: `git log a..b` nao se aplica.
    # O atraso se mede achando o commit mais recente em que o blob ainda era o servido.
    rc, hist, _ = sh(["git", "-C", HARNESS, "log", "--format=%H %h %ci %s", "--", caminho])
    if rc != 0:
        # nao conseguir listar o historico e indeterminavel, nao divergente —
        # sem historico nao da pra afirmar que o blob servido "nao existe" nele.
        detalhe = f"nao consegui listar o historico de {caminho} (git log saiu {rc})"
        itens = [(nome, resultado.indeterminavel(detalhe))]
        return resultado.relatorio("skill", nome, itens, _sha_release(), como_json=como_json)

    desde = None
    depois = []
    for linha in hist.splitlines():
        sha, curto_c, resto = linha.split(" ", 2)
        rc2, blob, _ = sh(["git", "-C", HARNESS, "rev-parse", f"{sha}:{caminho}"])
        if rc2 == 0 and blob.startswith(servido[:12]):
            desde = f"{curto_c} {resto}"
            break
        depois.append(f"{curto_c} {resto}")
    if desde:
        detalhe = f"{len(depois)} commit(s) desde que o servido subiu; servido corresponde a: {desde}"
        if not como_json:
            for linha in depois[:6]:
                print(f"            + {linha}")
    else:
        detalhe = "o blob servido nao existe na historia da fonte (copia editada a mao, ou historia reescrita)"

    itens = [(nome, resultado.divergente(detalhe))]
    return resultado.relatorio("skill", nome, itens, _sha_release(), como_json=como_json)


# --- classe: front ----------------------------------------------------------
# Conformidade de front: o instrumento reprova
# duas coisas — e sao as duas que esta classe mede, nenhuma a mais:
#
#   (1) tela de aplicacao FORA de `platafirma-ui`;
#   (2) artefato de front que MONTE SEGREDO de outra camada OU SIRVA ROTA DE API.
#
# NAO e a classe `superficie`: aquela mede o PRODUTOR do `.mcp.json` de cada superficie
# de conector (dominio MCP). Esta mede o LAYOUT do deploy de front — onde a tela mora e o
# que o artefato de front monta. Homonimos, dominios distintos; juntar os dois num verbo
# so era colidir dois sentidos de "superficie".
#
# O QUE E "TELA DE APLICACAO", medido pela arvore viva:
# `platafirma-ui/app/<superficie>/` sai como SERVICO por superficie. Uma tela e um
# diretorio com `index.html` E um `Dockerfile` que serve estatico (nginx) — nao a
# biblioteca (`src/`+`dist/`, que e a imagem versionada, nao uma superficie de aplicacao).
# A regra (1) reprova esse par onde ele more FORA de `platafirma-ui` — que e o caso que a
# migracao #187/#194/#196 desfez ao tirar `tela/` de `platafirma-rastreador` e faria
# reaparecer se alguem recriasse tela dentro de um repo de back.
#
# A regra (2) le, por tela em `platafirma-ui/app/<superficie>/`, o docker-compose e o
# nginx.conf da superficie:
#   - SEGREDO DE OUTRA CAMADA: `env_file`, `environment`, ou volume que monte `.env`/segredo
#     no compose da tela. O aceite do #195 e explicito: a stack de front "sem env_file, sem
#     .env, sem volume de segredo". O worktree de deploy do back copia o `.env` inteiro; a
#     tela nao tem `.env` para copiar, e e por construcao.
#   - ROTA DE API: `proxy_pass` no nginx da tela (encaminhar para um upstream de API). Quem
#     separa `/` de `/api` e o gate, no core — a casca da tela nao roteia dado. `try_files`
#     servindo `index.html` numa rota de VISAO (`/itens/{id}/ver`) NAO e servir API: e a
#     mesma casca noutro endereco. `proxy_pass` e o que reprova.
#
# So olha: le arvore e arquivo, nao sobe nada. Sai 0 sem divergencia, 1 com, 2 na chamada
# errada — como toda classe deste verbo.

UI_REPO = "platafirma-ui"
# `deploy/` sao WORKTREES de deploy (clones detached de outro repo, git worktree). Uma
# tela ali e a MESMA tela do repo de origem, servida para promover — nao uma segunda
# morada. Le-la como layout de origem e ler o clone de deploy como se fosse o repo, e
# foi o falso positivo medido ao instrumentar (deploy/rastreador-tela). Fora da varredura.
FRONT_FORA_DA_VARREDURA = ("deploy",)
# Excecao aberta: "Morada de `platafirma-core-landing` e de
# `harness-controle-tela`: superficies de front FORA do rastreador, NAO INVENTARIADAS
# contra este criterio." O #197, item 3, remata: vira card proprio, inventariar antes
# de ter o mecanismo e garimpo. Logo estas telas saem do VEREDITO deste card e entram
# como OBSERVACAO — reprova-las aqui seria julgar o que a decisao deixou aberto.
FRONT_ABERTAS = ("platafirma-core",)

# Sinais de "monta segredo de outra camada" num docker-compose de tela. `environment` e
# `env_file` sao as duas portas declaradas do compose; volume de `.env`/segredo e a terceira,
# por bind. A regra e por construcao ("a regua e por construcao, nao por frequencia").
_RE_ENV_FILE = re.compile(r"^[^#\n]*\benv_file\s*:", re.M)
_RE_ENVIRON = re.compile(r"^[^#\n]*\benvironment\s*:", re.M)
_RE_VOL_SEGREDO = re.compile(r"^[^#\n]*-\s*[^#\n]*(?:\.env|/run/secrets|secrets?/)", re.M | re.I)
# `proxy_pass` no nginx: encaminhar para upstream e servir rota de outra camada. E o unico
# sinal de "serve rota de API" — a casca por `try_files` nao encaminha nada.
_RE_PROXY_PASS = re.compile(r"^[^#\n]*\bproxy_pass\b\s+\S", re.M)


def _telas_de_front(raiz=None):
    """Diretorios de tela de aplicacao sob ~/AI: (dir_rel, repo, tem_index, tem_dockerfile).

    Uma tela e um diretorio que tem `index.html` E um `Dockerfile` que serve estatico. Varre
    os repos de topo ate 3 niveis (repo/app/<superficie>), sem seguir link nem entrar em
    .git/node_modules. A biblioteca (`dist/` da raiz do UI) tem index.html mas nao Dockerfile
    proprio de superficie no mesmo diretorio — nao casa, e e o certo: nao e tela de aplicacao.
    """
    raiz = raiz or os.path.expanduser("~/AI")
    if not os.path.isdir(raiz):  # runner de CI e estacao sem ~/AI: nao ha tela a varrer (#2856 linha 265)
        return []
    achados = []
    for topo in sorted(os.listdir(raiz)):
        if topo.startswith(".") or topo in FORA_DA_REGUA:
            continue
        if topo in FRONT_FORA_DA_VARREDURA:  # worktrees de deploy: mesma tela do repo de origem
            continue
        base = os.path.join(raiz, topo)
        if not os.path.isdir(base) or os.path.islink(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames
                           if not d.startswith(".") and d not in ("node_modules", "provas")]
            if dirpath.replace(base, "").count(os.sep) > 3:
                dirnames[:] = []
                continue
            tem_index = "index.html" in filenames
            tem_docker = "Dockerfile" in filenames
            if tem_index and tem_docker:
                achados.append((
                    os.path.relpath(dirpath, raiz), topo, tem_index, tem_docker,
                ))
    return achados


def _le(caminho):
    try:
        with open(caminho, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _viola_segredo_ou_api(dir_abs):
    """(monta_segredo, serve_api, detalhe) para uma tela em dir_abs.

    monta_segredo: compose da tela com env_file/environment/volume de segredo.
    serve_api    : nginx da tela com proxy_pass.
    """
    detalhe = []
    monta_segredo = False
    serve_api = False
    for nome in sorted(os.listdir(dir_abs)):
        p = os.path.join(dir_abs, nome)
        if not os.path.isfile(p):
            continue
        low = nome.lower()
        if low.endswith((".yml", ".yaml")) or low.startswith("docker-compose"):
            t = _le(p)
            if _RE_ENV_FILE.search(t):
                monta_segredo = True
                detalhe.append(f"{nome}: env_file")
            if _RE_ENVIRON.search(t):
                monta_segredo = True
                detalhe.append(f"{nome}: environment")
            if _RE_VOL_SEGREDO.search(t):
                monta_segredo = True
                detalhe.append(f"{nome}: volume de segredo (.env/secrets)")
        if low.endswith(".conf") or "nginx" in low:
            t = _le(p)
            if _RE_PROXY_PASS.search(t):
                serve_api = True
                detalhe.append(f"{nome}: proxy_pass")
    return monta_segredo, serve_api, detalhe


# --- o pacote da platafirma-ui ----------------------------------------------------------
# Tres cobradores, lidos da arvore de platafirma-ui, que a conferencia le como le as telas:
#   (R13) toda peca (`src/pf/<tag>.js`) tem pagina com ela montada (`exemplo/**/*.html`);
#   (R1)  toda tela (`app/<tela>/Dockerfile`) copia a biblioteca na versao do pacote
#         (`src/base/package.json`): `COPY --from=platafirma/ui:<versao>`;
#   (R45) o retrato do dicionario de atos (`src/retrato/atos.json`) grava em `sha_registro` o
#         sha do registro do ferramental de que saiu, e o servido tem de ser o mesmo.
# Nao conseguir olhar nunca sai conforme: sem retrato, ou sem fonte do sha do registro, o item
# e indeterminavel («nao consegui olhar»), nao verde.
PECAS_DIR = os.path.join("src", "pf")
PAGINAS_DIR = "exemplo"
PACOTE_JSON = os.path.join("src", "base", "package.json")
RETRATO_CAMINHO = os.path.join("src", "retrato", "atos.json")
_RE_COPY_UI = re.compile(r"^\s*COPY\s+(?:--\S+\s+)*--from=platafirma/ui:(\S+)", re.M)


def _sha_do_registro():
    """O sha do registro do ferramental SERVIDO, ou None quando nao ha de onde le-lo.

    O verbo e `acervo listar casa ferramental --retrato --json` (#3444): o registro guarda
    rotulo, volta e atalho por ato e emite o retrato com o sha dele, no campo `sha`. Sai None, e
    o item do retrato fica `nao consegui olhar`, nunca conforme, quando o verbo sai diferente de
    0, quando a saida nao e o JSON do esquema `retrato-ferramental/1` ou quando nao traz `sha`:
    nao ter de onde ler o sha nao e o retrato estar em dia."""
    rc, out, _ = sh([os.path.join(BIN_IRMAOS, "acervo"), "listar", "casa", "ferramental",
                     "--retrato", "--json"])
    if rc != 0:
        return None
    try:
        retrato = json.loads(out)
    except ValueError:
        return None
    if not isinstance(retrato, dict) or retrato.get("esquema") != "retrato-ferramental/1":
        return None
    sha = retrato.get("sha")
    return sha.strip() if isinstance(sha, str) and sha.strip() else None


def _ler_json(caminho):
    try:
        with open(caminho, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _base_do_pacote_da_release():
    """A arvore de platafirma-ui que a release serve (`current/ui`), ou None quando ela nao esta
    la. O pacote (pecas, versao das telas, retrato) se le dela e nao do clone compartilhado de
    ~/AI, que nao anda com a promocao: o clone dizia 0.7.6 e `sem retrato` com o pacote no ar em
    0.9.0 e o retrato servido."""
    base = os.path.join(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"), "ui")
    return base if os.path.isdir(base) else None


def _conferencias_do_pacote(raiz=None, base=None):
    """[(nome, Veredito)] das pecas, das telas e do retrato de platafirma-ui sob <raiz>, ou sob
    <base> quando a arvore do pacote esta noutro lugar (a da release)."""
    raiz = raiz or os.path.expanduser("~/AI")
    base = base or os.path.join(raiz, UI_REPO)
    if not os.path.isdir(base):
        return [(f"{UI_REPO} (pacote)", resultado.indeterminavel(
            f"nao consegui olhar: {UI_REPO} ausente em {raiz}"))]
    itens = []

    # R13 — peca sem pagina
    pecas_dir = os.path.join(base, PECAS_DIR)
    paginas_txt = []
    for dirpath, dirnames, filenames in os.walk(os.path.join(base, PAGINAS_DIR)):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "node_modules"]
        for fn in filenames:
            if fn.lower().endswith(".html"):
                paginas_txt.append(_le(os.path.join(dirpath, fn)))
    if not os.path.isdir(pecas_dir):
        itens.append((f"{UI_REPO} pecas", resultado.indeterminavel(
            f"nao consegui olhar: {PECAS_DIR}/ ausente")))
    else:
        for fn in sorted(os.listdir(pecas_dir)):
            # peca e `pf-*.js` (a tag e o nome do arquivo); `_composicao.js` e afins sao auxiliares
            if not (fn.startswith("pf-") and fn.endswith(".js")):
                continue
            tag = fn[:-3]
            nome = f"peca {tag}"
            monta = re.compile(r"<" + re.escape(tag) + r"[\s>/]")
            if any(monta.search(t) for t in paginas_txt):
                itens.append((nome, resultado.conforme()))
            else:
                itens.append((nome, resultado.divergente(
                    f"sem pagina com a peca montada: nenhum .html de {PAGINAS_DIR}/ traz <{tag}>")))

    # R1 — versao da tela contra a do pacote
    pacote = _ler_json(os.path.join(base, PACOTE_JSON))
    versao = pacote.get("version") if isinstance(pacote, dict) else None
    app_dir = os.path.join(base, "app")
    telas = sorted(d for d in (os.listdir(app_dir) if os.path.isdir(app_dir) else [])
                   if os.path.isfile(os.path.join(app_dir, d, "Dockerfile")))
    for tela in telas:
        nome = f"versao app/{tela}"
        if not versao:
            itens.append((nome, resultado.indeterminavel(
                f"nao consegui olhar: {PACOTE_JSON} sem version")))
            continue
        usadas = sorted(set(_RE_COPY_UI.findall(_le(os.path.join(app_dir, tela, "Dockerfile")))))
        if not usadas:
            itens.append((nome, resultado.indeterminavel(
                "nao consegui olhar: o Dockerfile nao tem COPY --from=platafirma/ui:<versao>")))
        elif usadas == [versao]:
            itens.append((nome, resultado.conforme()))
        else:
            itens.append((nome, resultado.divergente(
                f"copia a biblioteca em {', '.join(usadas)}; o pacote esta em {versao}")))

    # R1 (consumidores externos em current) — todo Dockerfile fora de platafirma-ui que copia
    # platafirma/ui:<versao> precisa acompanhar src/base/package.json de platafirma-ui.
    release_raiz = os.environ.get("PF_RELEASE_RAIZ", "/opt/platafirma")
    if os.path.isdir(release_raiz):
        for fam in sorted(os.listdir(release_raiz)):
            if not fam.startswith("platafirma-") or fam == UI_REPO:
                continue
            cur = os.path.join(release_raiz, fam, "current")
            if not os.path.isdir(cur):
                continue
            for dirpath, dirnames, filenames in os.walk(cur):
                dirnames[:] = sorted(
                    d for d in dirnames
                    if not d.startswith(".") and d not in ("node_modules", "__pycache__", ".venv", "venv")
                )
                for fn in sorted(filenames):
                    if fn != "Dockerfile" and not fn.startswith("Dockerfile."):
                        continue
                    caminho_df = os.path.join(dirpath, fn)
                    usadas = sorted(set(_RE_COPY_UI.findall(_le(caminho_df))))
                    if not usadas:
                        continue
                    rel_dir = os.path.relpath(dirpath, cur)
                    rotulo = f"{fam}/{rel_dir}" if rel_dir != "." else fam
                    if fn != "Dockerfile":
                        rotulo = f"{rotulo}/{fn}"
                    nome = f"versao {rotulo}"
                    if not versao:
                        itens.append((nome, resultado.indeterminavel(
                            f"nao consegui olhar: {PACOTE_JSON} sem version")))
                    elif usadas == [versao]:
                        itens.append((nome, resultado.conforme()))
                    else:
                        itens.append((nome, resultado.divergente(
                            f"copia a biblioteca em {', '.join(usadas)}; o pacote esta em {versao}")))

    # R45 — retrato contra o registro servido
    nome = "retrato do dicionario de atos"
    retrato = _ler_json(os.path.join(base, RETRATO_CAMINHO))
    if not isinstance(retrato, dict):
        itens.append((nome, resultado.indeterminavel(
            f"nao consegui olhar: sem retrato em {RETRATO_CAMINHO} (gerado no build)")))
    elif not retrato.get("sha_registro"):
        itens.append((nome, resultado.divergente(
            "o retrato nao grava sha_registro: sem ele nao se sabe de que registro saiu")))
    else:
        servido = _sha_do_registro()
        if not servido:
            itens.append((nome, resultado.indeterminavel(
                "nao consegui olhar: o registro do ferramental nao serve o sha para comparar")))
        elif str(retrato["sha_registro"]).strip() == str(servido).strip():
            itens.append((nome, resultado.conforme()))
        else:
            itens.append((nome, resultado.divergente(
                f"retrato gerado do registro {str(retrato['sha_registro'])[:12]}; o servido esta em "
                f"{str(servido)[:12]}: gerar de novo")))
    return itens


def conferir_front(alvo=None, como_json=False):
    """Conformidade de deploy de front.

    (1) tela de aplicacao fora de `platafirma-ui`;
    (2) artefato de front que monte segredo de outra camada ou sirva rota de API.

    Nao julga o contrato de custom element `pf-*` e token — isso e de outra
    regua. Julga o LAYOUT do deploy de front, e so ele.
    """
    telas = _telas_de_front()
    if alvo:
        telas = [t for t in telas if alvo in t[0]]

    raiz = os.path.expanduser("~/AI")
    fora = []       # regra 1: tela fora de platafirma-ui (e NAO declarada aberta pela 0057)
    montam = []     # regra 2a: monta segredo de outra camada
    servem = []     # regra 2b: serve rota de API
    conformes = []
    abertas = []    # superficies que a 0057 declara ABERTAS: observacao, nao veredito
    itens = []      # um item por tela medida; abertas fica fora — observacao, nao veredito
    for dir_rel, repo, _i, _d in telas:
        dir_abs = os.path.join(raiz, dir_rel)
        monta_segredo, serve_api, detalhe = _viola_segredo_ou_api(dir_abs)
        if repo in FRONT_ABERTAS:
            abertas.append({"tela": dir_rel, "repo": repo})
            continue  # nao inventariada contra este criterio
        problemas = []
        if repo != UI_REPO:
            fora.append({"tela": dir_rel, "repo": repo})
            problemas.append(f"mora em {repo}, nao em {UI_REPO}")
            # tela fora do UI ja reprova por (1); ainda assim medimos (2) para o relato.
        if monta_segredo:
            montam.append({"tela": dir_rel, "repo": repo, "detalhe": detalhe})
            problemas.append("monta segredo de outra camada: " + ", ".join(detalhe))
        if serve_api:
            servem.append({"tela": dir_rel, "repo": repo, "detalhe": detalhe})
            problemas.append("serve rota de API: " + ", ".join(detalhe))
        if problemas:
            itens.append((dir_rel, resultado.divergente("; ".join(problemas))))
        else:
            conformes.append(dir_rel)
            itens.append((dir_rel, resultado.conforme()))

    # o pacote (R1, R13, R45): so entra quando nao se pede uma tela especifica ou se pede o UI
    pacote_itens = []
    if not alvo or alvo in (UI_REPO, "pacote"):
        pacote_itens = _conferencias_do_pacote(raiz, _base_do_pacote_da_release())
        itens.extend(pacote_itens)
    pacote_diverge = [n for n, v in pacote_itens if v.estado == "divergente"]
    ok = not (fora or montam or servem or pacote_diverge)
    if not como_json:
        print(f"front — conformidade de deploy")
        if pacote_itens:
            n_ind = sum(1 for _, v in pacote_itens if v.estado == "indeterminavel")
            print(f"  pacote {UI_REPO} (pecas, versao das telas, retrato): {len(pacote_itens)} item(ns), "
                  f"{len(pacote_diverge)} divergente(s), {n_ind} nao consegui olhar")
        print(f"  telas de aplicacao medidas       : {len(telas)}")
        print(f"  (1) TELA FORA de {UI_REPO:<16}: {len(fora)}")
        for x in fora:
            print(f"      {x['tela']} — mora em {x['repo']}, nao em {UI_REPO}")
        print(f"  (2) MONTA SEGREDO de outra camada: {len(montam)}")
        for x in montam:
            print(f"      {x['tela']} — {', '.join(x['detalhe'])}")
        print(f"  (2) SERVE ROTA DE API            : {len(servem)}")
        for x in servem:
            print(f"      {x['tela']} — {', '.join(x['detalhe'])}")
        print(f"  conformes (em {UI_REPO}, sem segredo, sem proxy): {len(conformes)}")
        print(f"  veredito                         : {'em dia' if ok else 'divergente'}")
        if abertas:
            print("  --- observacao (nao entra no veredito) ---")
            print(f"  superficies declaradas ABERTAS   : {len(abertas)} (vira card proprio, #197 item 3)")
            for x in abertas:
                print(f"      {x['tela']} — {x['repo']}")
        print()
    return resultado.relatorio("front", alvo, itens, _sha_release(), como_json=como_json)


# --- classe: procedencia ----------------------------------------------------
# Mede uma coisa so: onde para cada caminho de execucao de ~/AI/bin
# (cabecalho e conta de capacidade sao de `conferir verbo`).
#
# A lista de excecoes NAO mora aqui: mora em docs/procedencia-do-harness.md. Excecao
# no codigo vira detalhe de implementacao, e o que ela cala e decisao de dono —
# tem que estar escrita onde alguem revise, com nome ao lado.

DOC_PROCEDENCIA = os.path.join(HARNESS, "docs", "procedencia-do-harness.md")
CLASSES_DE_EXCECAO = {"binario-de-terceiro"}


def _dono_e_motivo(comentario):
    """Extrai `dono:` e `motivo:` do comentario da linha. Falta de um dos dois
    invalida a excecao — meia excecao cala o alarme sem dizer de quem e a decisao."""
    baixo = comentario.lower()
    i, j = baixo.find("dono:"), baixo.find("motivo:")
    if i < 0 or j < 0 or j < i:
        return None, None
    dono = comentario[i + len("dono:"):j].strip().strip("·-—|,;").strip()
    motivo = comentario[j + len("motivo:"):].strip()
    return (dono or None), (motivo or None)


def excecoes_de_procedencia(caminho=DOC_PROCEDENCIA):
    """Le o documento de excecoes: (por_nome, por_classe, erros).

    Ausencia do arquivo nao e ausencia de excecao — e ausencia de lista, e reprova.
    """
    por_nome, por_classe, erros = {}, {}, []
    try:
        texto = open(caminho, errors="replace").read()
    except OSError:
        return por_nome, por_classe, [
            f"lista de excecoes ausente em {caminho} — ela e parte do predicado, nao anexo dele"]
    for n, linha in enumerate(texto.splitlines(), 1):
        s = linha.strip()
        for marca, destino in (("permite-classe:", por_classe), ("permite:", por_nome)):
            if not s.startswith(marca):
                continue
            corpo = s[len(marca):]
            nome, _, comentario = corpo.partition("#")
            nome = nome.strip()
            dono, motivo = _dono_e_motivo(comentario)
            if nome.startswith("<") or nome.endswith(">"):
                break            # ilustracao de forma no proprio documento, nao excecao
            if not nome:
                erros.append(f"linha {n}: `{marca}` sem nome")
            elif not dono or not motivo:
                erros.append(f"linha {n}: excecao {nome!r} sem dono e/ou motivo declarados")
            elif destino is por_classe and nome not in CLASSES_DE_EXCECAO:
                erros.append(f"linha {n}: classe {nome!r} nao existe — conhecidas: "
                             + ", ".join(sorted(CLASSES_DE_EXCECAO)))
            else:
                destino[nome] = (dono, motivo)
            break
    return por_nome, por_classe, erros


def conferir_procedencia(alvo, como_json=False):
    por_nome, por_classe, erros = excecoes_de_procedencia()
    raiz = os.path.realpath(HARNESS)
    dentro = fora = coberto = quebrado = 0
    entradas = []
    itens = []
    vistos = 0

    for i, erro in enumerate(erros, 1):
        itens.append((f"lista de exceções #{i}", resultado.divergente(erro)))

    for nome in sorted(os.listdir(BIN)):
        if alvo and alvo != nome:
            continue
        vistos += 1
        caminho = os.path.join(BIN, nome)
        destino = os.path.realpath(caminho)
        e_link = os.path.islink(caminho)
        opt_dir = "/opt/platafirma"
        prod_raiz = os.environ.get("PF_PROD_RAIZ", os.path.join(RAIZ, "var", "prod")).rstrip(os.sep)
        fam_bin = os.path.join(prod_raiz, "platafirma-harness")
        if not os.path.exists(caminho):
            veredito, detalhe = "quebrado", f"symlink sem destino: {destino}"
        elif (
            destino == raiz
            or destino.startswith(raiz + os.sep)
            or destino.startswith(fam_bin + os.sep)
            or destino.startswith(opt_dir + os.sep)
            or (e_link and (os.readlink(caminho).startswith(fam_bin + os.sep) or os.readlink(caminho).startswith(opt_dir + os.sep)))
        ):
            veredito, detalhe = "harness", destino
        elif nome in por_nome:
            veredito, detalhe = "excecao", "%s — %s (dono: %s)" % (destino, por_nome[nome][1], por_nome[nome][0])
        elif not e_link and not e_script(caminho) and "binario-de-terceiro" in por_classe:
            veredito, detalhe = "excecao-classe", "binario-de-terceiro (dono: %s)" % por_classe["binario-de-terceiro"][0]
        elif not e_link:
            veredito, detalhe = "fora", "arquivo comum em ~/AI/bin — copia nao e forma valida de instalacao"
        else:
            veredito, detalhe = "fora", destino

        # "quebrado" (symlink sem destino) e "nao consegui resolver", nao
        # "fora" — indeterminavel, nao divergente. So "fora" de fato e reprovacao.
        if veredito == "harness":
            dentro += 1
            itens.append((nome, resultado.conforme()))
        elif veredito in ("excecao", "excecao-classe"):
            coberto += 1
            itens.append((nome, resultado.conforme()))
        elif veredito == "quebrado":
            quebrado += 1
            itens.append((nome, resultado.indeterminavel(detalhe)))
        else:
            fora += 1
            itens.append((nome, resultado.divergente(detalhe)))
        entradas.append({"nome": nome, "veredito": veredito, "destino": destino, "detalhe": detalhe})

    if alvo and vistos == 0:
        msg = f"{alvo!r} nao e entrada de {BIN}"
        print(json.dumps({"erro": msg}) if como_json else f"\n{msg}")
        return 1

    if not como_json:
        print(f"\n## procedencia dos caminhos de execucao em {BIN}")
        print(f"    lista de excecoes: {DOC_PROCEDENCIA}")
        for e in erros:
            print(f"    LISTA   : {e}")
        for e in entradas:
            if e["veredito"] == "harness" and not alvo:
                continue
            marca = {"harness": "ok      ", "excecao": "excecao ", "excecao-classe": "excecao ",
                     "quebrado": "QUEBRADO", "fora": "FORA    "}[e["veredito"]]
            print(f"    {marca}: {e['nome']:<16} {e['detalhe']}")
        print(f"\n    {dentro} dentro do harness . {coberto} excecao declarada . {fora} fora . "
              f"{quebrado} quebrado (nao consegui resolver)")
        if fora:
            print("    Caminho de execucao fora do harness sem linha em docs/procedencia-do-harness.md.")
            print("    Ou o arquivo se muda para o harness, ou a excecao se declara la — com dono e motivo.")
        print()

    return resultado.relatorio("procedencia", alvo, itens, _sha_release(), como_json=como_json)


def _norm(texto):
    return " ".join(texto.split())
# Conexão do golden record servido — espelha bin/_acervo/registrar (verbo `acervo registrar`):
# schema `acervo` no container rag-extractor-pg. Constantes faltavam e _ferramental_psql
# estourava NameError antes de qualquer checagem (fix de harness, ia, exec spec_pesquisa-web).
FERRAMENTAL_PG = "rag-extractor-pg"
FERRAMENTAL_DB = "rag_extractor"
FERRAMENTAL_USR = "analise_leitura"
FERRAMENTAL_PGOPTIONS = "-c default_transaction_read_only=on"


def _ferramental_psql(sql):
    """(linhas|None, erro|None). Le a tabela via docker exec, como o resto do verbo,
    com papel de leitura e transacao somente-leitura."""
    env = dict(os.environ)
    env.setdefault("DOCKER_HOST", f"unix:///run/user/{os.getuid()}/docker.sock")
    p = subprocess.run(
        ["docker", "exec", "-e", f"PGOPTIONS={FERRAMENTAL_PGOPTIONS}", "-i",
         FERRAMENTAL_PG, "psql", "-X", "-U", FERRAMENTAL_USR,
         "-d", FERRAMENTAL_DB, "-tAF|", "-v", "ON_ERROR_STOP=1", "-c", sql],
        capture_output=True, text=True, env=env)
    if p.returncode != 0:
        return None, (p.stderr or p.stdout or f"psql saiu {p.returncode}").strip()[:200]
    return [l for l in p.stdout.splitlines() if l.strip()], None


def conferir_ferramental(alvo, como_json=False):
    import yaml
    itens = []
    nome_bin = "verbo declarado em registro/porta.yaml resolve em bin/"
    arq = os.path.join(HARNESS, "registro", "porta.yaml")
    if not os.path.isfile(arq):
        arq = os.path.join(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"),
                           "harness", "registro", "porta.yaml")
    if not os.path.isfile(arq):
        motivo = f"registro/porta.yaml ausente ({arq})"
        if not como_json:
            print(f"  ??  {nome_bin}: {motivo}")
        itens.append((nome_bin, resultado.indeterminavel(motivo)))
        return resultado.relatorio("ferramental", alvo, itens, _sha_release(), como_json=como_json)
    try:
        with open(arq, encoding="utf-8") as fh:
            doc = yaml.safe_load(fh) or {}
    except (OSError, yaml.YAMLError) as e:
        motivo = f"nao consegui ler registro/porta.yaml: {e}"
        if not como_json:
            print(f"  ??  {nome_bin}: {motivo}")
        itens.append((nome_bin, resultado.indeterminavel(motivo)))
        return resultado.relatorio("ferramental", alvo, itens, _sha_release(), como_json=como_json)
    verbos = doc.get("verbos") if isinstance(doc, dict) else None
    if not isinstance(verbos, dict):
        itens.append((nome_bin, resultado.divergente("registro/porta.yaml sem mapa 'verbos'")))
        return resultado.relatorio("ferramental", alvo, itens, _sha_release(), como_json=como_json)
    falhas_bin = []
    for slug in sorted(verbos):
        if alvo and alvo != slug:
            continue
        if not (os.path.exists(os.path.join(HARNESS, "bin", slug)) or os.path.exists(os.path.join(BIN, slug))):
            falhas_bin.append(f"verbo {slug!r} declarado em registro/porta.yaml nao existe em bin/")
    if not como_json:
        for t in falhas_bin:
            print(f"  FALHA  {t}")
    if falhas_bin:
        itens.append((nome_bin, resultado.divergente("; ".join(falhas_bin))))
    else:
        itens.append((nome_bin, resultado.conforme()))
    return resultado.relatorio("ferramental", alvo, itens, _sha_release(), como_json=como_json)


EXISTE_TIPOS = ("cadeira", "chapeu", "skill", "verbo", "card", "arquivo", "mesa", "entidade")


def conferir_existe(tipo, nome, como_json=False):
    """Fato de existencia com ancora colavel — produtor da linha `NEGATIVA:`
    (gate da conduta do dono; mesa ia #8, 26/08/2026).

    A primeira linha da saida e a ancora. Exit 0 existe, 1 nao existe, 2
    indeterminavel — fonte fora do ar NUNCA vira 1: ausencia de resposta nao e
    evidencia de ausencia, e `indeterminavel` nao ancora negativa.
    """
    raiz_bin = BIN_IRMAOS

    def sai(existe, evidencia, extra=None):
        marca = "existe" if existe else "nao-existe"
        linha = f"{marca}: {tipo} {nome} — {evidencia}"
        if como_json:
            print(json.dumps({"existe": existe, "tipo": tipo, "nome": nome,
                              "ancora": linha, "extra": extra}, ensure_ascii=False))
        else:
            print(linha)
            if extra:
                print(f"  {extra}")
        return 0 if existe else 1

    def indeterminavel(motivo):
        linha = f"indeterminavel: {tipo} {nome} — {motivo}"
        if como_json:
            print(json.dumps({"existe": None, "tipo": tipo, "nome": nome,
                              "ancora": linha}, ensure_ascii=False))
        else:
            print(linha)
            print("  nao saber e informacao — isto NAO ancora uma NEGATIVA.")
        # indeterminavel epistemico ("nao consegui olhar") alinha
        # com a regua nova de conferir (0/1/5), nao com o exit 2 de uso incorreto do
        # bloco `if tipo not in EXISTE_TIPOS` acima — os dois sao "2" por acidente de
        # historia, nao por serem a mesma coisa.
        return 5

    if tipo not in EXISTE_TIPOS or not nome:
        print(f"uso: conferir existe <{'|'.join(EXISTE_TIPOS)}> <nome> [--json]",
              file=sys.stderr)
        return 2

    if tipo == "cadeira":
        alvo = nome
        for pref in ("claudinho-", "claudinha-"):
            if alvo.lower().startswith(pref):
                alvo = alvo[len(pref):]
        st, corpo, erro = _olaria_post("/listar", {"classe": "persona"})
        if erro or st != 200 or not isinstance(corpo, dict):
            return indeterminavel(erro or f"Olaria respondeu {st}")
        cadeiras = sorted(str(c).removeprefix("persona:") for c in (corpo.get("chaves") or []))
        return sai(alvo in cadeiras,
                   f"Olaria lista {len(cadeiras)} personas: {', '.join(cadeiras)}")

    if tipo == "chapeu":
        st, corpo, erro = _olaria_post("/listar", {"classe": "chapeu"})
        if erro or st != 200 or not isinstance(corpo, dict):
            return indeterminavel(erro or f"Olaria respondeu {st}")
        cadeira_pedida, _, chapeu_pedido = nome.rpartition("/")
        for pref in ("claudinho-", "claudinha-"):
            if cadeira_pedida.lower().startswith(pref):
                cadeira_pedida = cadeira_pedida[len(pref):]
        chapeus = sorted(str(c).removeprefix("chapeu:") for c in (corpo.get("chaves") or []))
        achados = [x for x in chapeus
                   if (x == chapeu_pedido or x.endswith("/" + chapeu_pedido))
                   and (not cadeira_pedida or x.startswith(cadeira_pedida + "/"))]
        if achados:
            return sai(True, f"Olaria tem {', '.join(achados)}")
        return sai(False, f"Olaria lista {len(chapeus)} chapeus e nenhum casa com {nome!r}",
                   ", ".join(chapeus))

    if tipo == "skill":
        pasta = os.path.join(RAIZ, "platafirma-harness", "skills")
        if not os.path.isdir(pasta):
            return indeterminavel(f"{pasta} inacessivel")
        skills = sorted(p for p in os.listdir(pasta)
                        if os.path.isfile(os.path.join(pasta, p, "SKILL.md")))
        return sai(nome in skills, f"skills/ lista {len(skills)}: {', '.join(skills)}")

    if tipo == "verbo":
        caminho = os.path.join(raiz_bin, nome)
        if os.path.exists(caminho):
            return sai(True, f"{caminho} -> {os.path.realpath(caminho)}")
        return sai(False, f"{raiz_bin} nao resolve {nome!r}")

    if tipo == "card":
        ident = nome.lstrip("#")
        rc, out, err = sh([os.path.join(raiz_bin, "tarefas"), "ler", ident])
        # Existencia pelo CABECALHO no stdout, nunca pelo rc: `tarefas ler`
        # imprime o item e sai 1 (medido 26/08/2026, card 2789).
        linhas = [l.strip() for l in out.splitlines() if l.strip()]
        cab = next((l for l in linhas if l.startswith(f"#{ident} ")), None)
        if cab:
            return sai(True, f"tarefas ler {ident}: {cab[:120]}")
        msg = (((err or out).strip().splitlines()) or [f"exit {rc}"])[0]
        baixa = msg.lower()
        if any(t in baixa for t in ("nao encontrad", "não encontrad",
                                     "inexistente", "nao existe", "não existe")):
            return sai(False, f"tarefas ler {ident}: {msg[:120]}")
        return indeterminavel(f"tarefas ler saiu {rc} sem cabecalho #{ident}: {msg[:120]}")

    if tipo == "arquivo":
        p = nome if os.path.isabs(nome) else os.path.join(RAIZ, nome)
        p = os.path.normpath(p)
        if os.path.exists(p):
            st = os.stat(p)
            quando = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
            rc, out, _ = sh(["git", "-C", os.path.dirname(p) if os.path.isfile(p) else p,
                             "log", "-1", "--format=%h %cs", "--", p])
            extra = f"git log -1: {out}" if rc == 0 and out else None
            return sai(True, f"{st.st_size} B, mtime {quando}", extra)
        pai = os.path.dirname(p)
        while pai and pai != os.path.sep and not os.path.isdir(pai):
            pai = os.path.dirname(pai)
        return sai(False, f"nao ha {p}; ultimo diretorio existente: {pai or '/'}")

    if tipo == "mesa":
        rc, out, err = sh([os.path.join(raiz_bin, "mesa"), "ver"])
        if rc != 0:
            msg = ((err or out).strip().splitlines() or [""])[0]
            return indeterminavel(f"mesa ver saiu {rc}: {msg[:120]}")
        n = nome.lstrip("#")
        for linha in out.splitlines():
            if linha.strip().startswith(f"#{n} "):
                return sai(True, f"mesa ver: {linha.strip()[:120]}")
        return sai(False, "mesa ver nao lista #%s (cadeira %s)"
                   % (n, os.environ.get("PF_CADEIRA", "?")))

    if tipo == "entidade":
        # A fonte anterior (`acervo consultar casa termo`) foi removida: o schema
        # casa que ele lia foi apagado no #4211. Sem fonte, indeterminavel, nunca negativa.
        return indeterminavel("fonte removida (acervo consultar saiu em 13/11/2026); a entidade se confere "
                              f"no catalogo via ontologia: infra rodar ontologia -- ler shape {nome}")

    return 2


def _card_avancou_alem_de_execucao(cabecalho):
    """O estado do card, lido do cabecalho de `tarefas ler`, ja passou de
    em-execucao? Os 6 estados do ciclo (arq citado no #348) sao em-lapidacao . em-parecer
    . em-refinamento-tecnico . em-execucao . em-homologacao . entregue — qualquer um dos
    tres primeiros e "nao andou ainda"; dai pra frente, o commit tem onde se apoiar.
    Incidente tem estados proprios: detectado ainda nao andou; em-mitigacao,
    mitigado e resolvido ja andaram (o conserto citou o incidente e a conferencia
    o acusou depois de resolvido)."""
    baixo = cabecalho.lower()
    return any(s in baixo for s in ("execu", "homolog", "entreg", "encerr", "mitig", "resolv"))


def conferir_card(alvo, como_json=False):
    """Commit em origin/main (familia platafirma-harness) citando
    #N — na mensagem, ou num ramo fabrica/N-* ainda vivo — nos ultimos 14 dias, com o
    card #N no rastreador ainda ANTES de em-execucao: item divergente. Fecha #348
    ("conferir mede card citado em commit cujo estado nao andou").

    Escopo desta primeira versao: so a familia platafirma-harness, porque e a unica cujo
    checkout (HARNESS) este arquivo ja resolve com confianca. Estender as
    demais familias da release exige confirmar a convencao de caminho do checkout de
    cada uma — nao adivinhado aqui; ver nota na entrega do card.
    """
    if not alvo:
        if como_json:
            print(json.dumps({"erro": "uso: conferir card <n> [--json]"}))
            return 2
        uso("card exige o numero do card (ex.: conferir card 3142)")
    ident = alvo.lstrip("#")
    raiz_bin = BIN_IRMAOS

    rc, out, _ = sh(["git", "-C", HARNESS, "log", "origin/main", "--since=14.days.ago",
                      "-E", "--grep", rf"#{ident}\b", "--format=%H %cI"])
    achados = []
    if rc == 0:
        for linha in out.splitlines():
            linha = linha.strip()
            if not linha:
                continue
            sha, _, quando = linha.partition(" ")
            achados.append((sha, quando))
    rc2, out2, _ = sh(["git", "-C", HARNESS, "branch", "-a", "--list", f"*fabrica/{ident}-*"])
    ramos = [l.strip().lstrip("* ").strip() for l in out2.splitlines() if l.strip()] if rc2 == 0 else []

    nome_item = f"#{ident}"
    if not achados and not ramos:
        itens = [(nome_item, resultado.conforme())]
        return resultado.relatorio("card", alvo, itens, _sha_release(), como_json=como_json)

    rc3, out3, err3 = sh([os.path.join(raiz_bin, "tarefas"), "ler", ident])
    linhas_cab = [l.strip() for l in out3.splitlines() if l.strip()]
    cab = next((l for l in linhas_cab if l.startswith(f"#{ident} ")), None)
    if not cab:
        msg = ((err3 or out3).strip().splitlines() or [f"exit {rc3}"])[0]
        itens = [(nome_item, resultado.indeterminavel(
            f"commit(s)/ramo citam #{ident}, mas tarefas ler nao devolveu cabecalho: {msg[:200]}"))]
        return resultado.relatorio("card", alvo, itens, _sha_release(), como_json=como_json)

    quando = achados[0][1] if achados else None
    if not quando and ramos:
        rcq, outq, _ = sh(["git", "-C", HARNESS, "log", "-1", "--format=%cI", ramos[0]])
        quando = outq.strip() if rcq == 0 and outq.strip() else None

    if _card_avancou_alem_de_execucao(cab):
        itens = [(nome_item, resultado.conforme(desde=quando))]
    else:
        motivo = f"commit/ramo cita #{ident}, mas o rastreador ainda diz: {cab[:160]}"
        if achados:
            motivo += f" (sha {achados[0][0][:7]})"
        if ramos:
            motivo += f"; ramo(s): {', '.join(ramos[:3])}"
        itens = [(nome_item, resultado.divergente(motivo, desde=quando))]
    return resultado.relatorio("card", alvo, itens, _sha_release(), como_json=como_json)



def _carrega_yaml(caminho):
    try:
        import yaml
    except Exception as e:                                       # noqa: BLE001
        return None, f"pyyaml ausente: {e}"
    try:
        with open(caminho, encoding="utf-8") as fh:
            return (yaml.safe_load(fh) or {}), None
    except OSError as e:
        return None, str(e)


def conferir_alcance(sujeito, fonte, como_json=False):
    """5 saltos da cadeia de acesso sujeito->fonte numa chamada: identidade,
    credencial, PDP, rede, ACL do alvo. So olha; nao muda nada.

    MEDIDOR, nao validador: onde o alvo nao tem ACL canonica (portao paralelo que
    nao conhece papel nem dominio), DECLARA — nao presume um canon inexistente. As
    5 fontes-de-verdade:
      identidade -> core/acesso/sujeitos.yaml
      credencial -> core/acesso/sujeitos.yaml (client/conta/usuario/segredos) [+ realm]
      PDP        -> core/acesso/politica.yaml
      rede       -> core/acesso/superficies.yaml::ingress
      ACL        -> core/acesso/superficies.yaml::portao

    Exit 0 cadeia inteira; 1 elo modelado quebra; 2 indeterminavel (fonte/catalogo).
    """
    if not sujeito or not fonte:
        print("uso: conferir alcance <sujeito> <fonte>", file=sys.stderr)
        print("     fontes: board, fila, mesa, registro, wiki, acervo", file=sys.stderr)
        return 2
    nome_item = f"{sujeito} -> {fonte}"
    alvo = f"{sujeito} {fonte}"
    # a cadeia mora em bin/_lint/alcance.py; aqui so se imprime
    from _lint.alcance import cadeia_de_alcance
    c = cadeia_de_alcance(sujeito, fonte, HARNESS, POLITICA_DIR)
    if not c["saltos"]:
        itens = [(nome_item, resultado.indeterminavel(c["motivo"]))]
        return resultado.relatorio("alcance", alvo, itens, _sha_release(), como_json=como_json)
    saltos, elo, nota = c["saltos"], c["elo"], c["nota"]
    rede_ok = True if c["fechou"] else None
    veredito = {"conforme": resultado.conforme,
                "divergente": resultado.divergente,
                "indeterminavel": resultado.indeterminavel}[c["estado"]](
                    *([c["motivo"]] if c["motivo"] else []))

    if not como_json:
        print(f"alcance: {sujeito} -> {fonte}")
        for i, (s, v, d, fv) in enumerate(saltos, 1):
            print(f"  {i} {s:12}: {v} — {d}")
            print(f"       fonte-de-verdade: {fv}")
        if rede_ok is None:
            print(f"  => indeterminavel: {fonte!r} nao esta no catalogo de superficies; a cadeia nao fecha.")
        elif elo is None:
            print(f"  => cadeia INTEIRA: {sujeito} alcanca {fonte} pela cadeia modelada.")
        else:
            print(f"  => elo mais fraco: {elo[0]} — {elo[1]}. {sujeito} NAO alcanca {fonte} pela cadeia modelada.")
        if nota:
            print(f"  {nota}")

    itens = [(nome_item, veredito)]
    return resultado.relatorio("alcance", alvo, itens, _sha_release(), como_json=como_json)


def _resumo_pdp_dir(pdp_dir):
    """Calcula o resumo SHA-256 de politica.yaml e sujeitos.yaml num diretorio PDP."""
    try:
        with open(os.path.join(pdp_dir, "politica.yaml"), "rb") as fp:
            pol_b = fp.read()
        with open(os.path.join(pdp_dir, "sujeitos.yaml"), "rb") as fs:
            suj_b = fs.read()
        return hashlib.sha256(pol_b + b"\0" + suj_b).hexdigest()
    except OSError:
        return None


def _resumo_pdp_auditoria(log_dir):
    """Procura o ultimo evento `pep_politica_carregada` nos logs JSONL do servico."""
    if not log_dir or not os.path.isdir(log_dir):
        return None
    try:
        arquivos = sorted(
            (os.path.join(log_dir, f) for f in os.listdir(log_dir) if f.endswith(".jsonl")),
            reverse=True,
        )
    except OSError:
        return None
    for arq in arquivos[:3]:
        try:
            with open(arq, encoding="utf-8", errors="replace") as fh:
                linhas = fh.readlines()
        except OSError:
            continue
        for linha in reversed(linhas):
            if "pep_politica_carregada" not in linha:
                continue
            try:
                reg = json.loads(linha)
            except ValueError:
                continue
            res = str(reg.get("resumo") or "").strip()
            if re.fullmatch(r"[0-9a-f]{64}", res):
                return res
    return None


def _sonda_pdp_servidor(s, current_link="/opt/platafirma/current"):
    """Consulta o resumo (SHA-256) da politica e dos sujeitos efetivamente carregados pelo PEP.
    Ordem: (1) cabecalho `x-pf-pdp-resumo` ou campo `pdp_resumo` no `/health`;
    (2) linha de auditoria `pep_politica_carregada`;
    (3) com `/health` respondendo 200, resumo lido do mount interno do processo/conteiner."""
    import urllib.request
    health_ok = False
    url = s.get("health_url")
    if url:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                health_ok = (200 <= getattr(resp, "status", 200) < 300)
                hdr = resp.headers.get("x-pf-pdp-resumo") or ""
                if re.fullmatch(r"[0-9a-f]{64}", hdr.strip()):
                    return hdr.strip(), "/health:x-pf-pdp-resumo"
                corpo = resp.read().decode("utf-8", errors="replace").strip()
                if corpo.startswith("{"):
                    dados = json.loads(corpo)
                    res = str(dados.get("pdp_resumo") or dados.get("resumo_pdp") or "").strip()
                    if re.fullmatch(r"[0-9a-f]{64}", res):
                        return res, "/health:json"
        except Exception as e:
            return None, f"/health inacessivel ({e})"

    res_log = _resumo_pdp_auditoria(s.get("log_dir"))
    if res_log:
        return res_log, "auditoria:pep_politica_carregada"

    if health_ok and s.get("tipo") == "compose" and s.get("container") and s.get("container_pdp"):
        cmd = [
            "docker", "exec", s["container"], "python3", "-c",
            "import hashlib,sys;p=open(sys.argv[1]+'/politica.yaml','rb').read();"
            "s=open(sys.argv[1]+'/sujeitos.yaml','rb').read();"
            "print(hashlib.sha256(p+b'\\0'+s).hexdigest())",
            s["container_pdp"],
        ]
        rc, out, _ = sh(cmd)
        if rc == 0 and re.fullmatch(r"[0-9a-f]{64}", out.strip()):
            return out.strip(), f"container:{s['container']}:{s['container_pdp']}"

    if health_ok and s.get("tipo") == "systemd" and s.get("unit"):
        rc, out, _ = sh(["systemctl", "--user", "show", s["unit"], "-p", "MainPID", "--value"])
        pid = out.strip()
        if rc == 0 and pid.isdigit() and int(pid) > 0:
            res_proc = _resumo_pdp_dir(f"/proc/{pid}/root{s['esperado']}")
            if res_proc:
                return res_proc, f"proc:{s['unit']}"

    return None, f"sem resumo exposto por {s['nome']}"


def conferir_pdp(alvo=None, como_json=False, *, sonda_pdp=None):
    """Confere que cada ponto de obediencia (PEP) carrega o mesmo resumo de politica.yaml e
    sujeitos.yaml da release no ar em /opt/platafirma/current/core/acesso."""
    current_link = os.environ.get("PF_CURRENT_LINK", "/opt/platafirma/current")
    tag_current = None
    resumo_esperado = None
    if os.path.exists(current_link):
        try:
            real_curr = os.path.realpath(current_link)
            tag_current = os.path.basename(real_curr)
            resumo_esperado = _resumo_pdp_dir(os.path.join(real_curr, "core", "acesso"))
        except Exception:
            tag_current = None
            resumo_esperado = None

    servidores = [
        {
            "nome": "porta",
            "tipo": "systemd",
            "esperado": "/opt/platafirma/current/core/acesso",
            "health_url": "http://127.0.0.1:8010/health",
            "log_dir": os.path.join(INSTANCIA, "var", "log", "ops"),
            "unit": "porta.service",
        },
        {
            "nome": "wiki-mcp",
            "tipo": "compose",
            "esperado": "/opt/platafirma/current/core/acesso",
            "health_url": "http://127.0.0.1:8090/health",
            "log_dir": os.path.join(INSTANCIA, "var", "log", "wiki-mcp"),
            "container": "plataforma-wiki-mcp-1",
            "container_pdp": "/opt/pf/politica-acesso",
        },
        {
            "nome": "rastreador-api",
            "tipo": "compose",
            "esperado": "/opt/platafirma/current/core/acesso",
            "health_url": "http://127.0.0.1:8120/health",
            "container": "rastreador-api",
            "container_pdp": "/app/politica-acesso",
        },
    ]

    sondar = sonda_pdp or _sonda_pdp_servidor

    if not como_json:
        print("\n## conferir pdp — servidores com PEP × resumo da política na release")
        print("    metodo: compara resumo SHA-256 de politica.yaml + sujeitos.yaml carregados com a release current")
        print(f"    tag corrente: {tag_current or '(nenhuma)'} · resumo esperado: {(resumo_esperado or '(indisponivel)')[:12]}\n")

    itens = []
    for s in servidores:
        nome = s["nome"]
        if alvo and alvo != nome:
            continue
        pdp_path = s["esperado"]
        tag_servidor = tag_current if tag_current else "(sem tag)"
        if not tag_current or not resumo_esperado:
            v = resultado.indeterminavel("release em current nao encontrada ou sem tag")
            detalhe = f"(tag: {tag_servidor})"
        else:
            resumo_srv, fonte = sondar(s, current_link)
            if not resumo_srv:
                v = resultado.indeterminavel(f"nao consegui ler o resumo da politica em {nome}: {fonte}")
                detalhe = f"(tag: {tag_servidor}, resumo: ?? via {fonte})"
            elif resumo_srv != resumo_esperado:
                v = resultado.divergente(
                    f"resumo carregado ({resumo_srv[:12]} via {fonte}) difere da release current ({resumo_esperado[:12]})"
                )
                detalhe = f"(tag: {tag_servidor}, carregado: {resumo_srv[:12]} != esperado: {resumo_esperado[:12]})"
            else:
                v = resultado.conforme()
                detalhe = f"(tag: {tag_servidor}, resumo: {resumo_srv[:12]} via {fonte})"
        if not como_json:
            marca = {"conforme": "ok ", "divergente": "NAO", "indeterminavel": "?? "}[v.estado]
            print(f"    {marca}: {nome:<16} {pdp_path} {detalhe}")
        itens.append((nome, v))

    if not como_json:
        print()
    return resultado.relatorio("pdp", alvo, itens, _sha_release(), como_json=como_json)


def conferir_stack_porta(unit_path=None, segredo_tunel=None):
    """Confere a regra 4406.r2 na stack porta:
    - porta.service não pode declarar EnvironmentFile;
    - porta/TUNNEL_TOKEN não pode ser legível pela conta claudinho (deve ser root:root 0600).
    """
    import stat as _stat
    from pathlib import Path as _Path

    itens = []
    u_path = _Path(unit_path) if unit_path else (_Path.home() / ".config" / "systemd" / "user" / "porta.service")
    if u_path.is_file():
        try:
            linhas = u_path.read_text(encoding="utf-8", errors="replace").splitlines()
            tem_env_file = any(
                l.strip().startswith("EnvironmentFile=") and l.strip() != "EnvironmentFile="
                for l in linhas
                if l.strip() and not l.strip().startswith(("#", ";"))
            )
            if tem_env_file:
                itens.append((
                    "porta.service (4406.r2)",
                    resultado.divergente("porta.service declara EnvironmentFile (viola regra 4406.r2)"),
                ))
            else:
                itens.append(("porta.service (4406.r2)", resultado.conforme()))
        except OSError as exc:
            itens.append(("porta.service (4406.r2)", resultado.indeterminavel(f"nao consegui ler {u_path}: {exc}")))
    else:
        itens.append(("porta.service (4406.r2)", resultado.divergente(f"unit ausente: {u_path} (4406.r2)")))

    s_path = _Path(segredo_tunel) if segredo_tunel else (_Path(INSTANCIA) / "segredos" / "porta" / "TUNNEL_TOKEN")
    try:
        st = s_path.stat()
    except PermissionError:
        # Diretório /srv/platafirma/casa/segredos/porta com modo 0700 root:root impede stat por claudinho:
        # isso comprova que o token está fora do alcance da conta claudinho.
        itens.append(("porta/TUNNEL_TOKEN (4406.r2)", resultado.conforme()))
    except FileNotFoundError:
        itens.append(("porta/TUNNEL_TOKEN (4406.r2)", resultado.divergente(f"segredo ausente: {s_path} (4406.r2)")))
    else:
        modo = _stat.S_IMODE(st.st_mode)
        legivel_claudinho = (
            (os.geteuid() != 0 and os.access(s_path, os.R_OK))
            or st.st_uid != 0
            or (modo & 0o077) != 0
        )
        if legivel_claudinho:
            itens.append((
                "porta/TUNNEL_TOKEN (4406.r2)",
                resultado.divergente(
                    f"porta/TUNNEL_TOKEN legivel pela conta claudinho (uid={st.st_uid} modo={oct(modo)}; viola regra 4406.r2)"
                ),
            ))
        else:
            itens.append(("porta/TUNNEL_TOKEN (4406.r2)", resultado.conforme()))
    itens.append(conferir_execstart_porta(unit_path=u_path))
    itens.extend(conferir_configuracao_porta())
    return itens


def _extrair_execstart_uvicorn(linhas):
    """Extrai (eh_factory, alvo_asgi) da primeira linha ExecStart= com uvicorn."""
    import shlex as _shlex

    for raw in linhas:
        s = raw.strip()
        if not s or s.startswith(("#", ";")):
            continue
        if not s.startswith("ExecStart="):
            continue
        val = s.split("=", 1)[1].strip()
        if "uvicorn" not in val:
            continue
        tokens = _shlex.split(val)
        eh_factory = "--factory" in tokens
        alvo = next((t for t in tokens[1:] if ":" in t and not t.startswith("-")), None)
        if alvo:
            return eh_factory, alvo
    return None


def _resolver_arvore_porta(prod, core_dir=None):
    from pathlib import Path as _Path

    if core_dir:
        return _Path(core_dir)
    env_dir = os.environ.get("PF_PORTA_DIR") or os.environ.get("PF_CORE_DIR")
    if env_dir:
        return _Path(env_dir)
    cand_porta = prod / "current" / "porta"
    if (cand_porta / "porta").is_dir():
        return cand_porta
    return prod / "current" / "core"


def conferir_execstart_porta(unit_path=None, core_dir=None):
    """Confere se o ExecStart de porta.service converge com deploy/setup-porta.sh (ou setup-ops.sh)."""
    from pathlib import Path as _Path

    prod = _Path(os.environ.get("PF_PROD_RAIZ") or PROD_RAIZ)
    u_path = _Path(unit_path) if unit_path else (_Path.home() / ".config" / "systemd" / "user" / "porta.service")
    arvore = _resolver_arvore_porta(prod, core_dir=core_dir)
    setup_path = arvore / "deploy" / "setup-porta.sh"
    if not setup_path.is_file():
        setup_path = arvore / "deploy" / "setup-ops.sh"

    if not u_path.is_file():
        return ("porta.service ExecStart", resultado.divergente(f"unit ausente: {u_path}"))
    if not setup_path.is_file():
        return ("porta.service ExecStart", resultado.indeterminavel(f"setup da porta ausente em {arvore}"))

    try:
        inst = _extrair_execstart_uvicorn(u_path.read_text(encoding="utf-8", errors="replace").splitlines())
        decl = _extrair_execstart_uvicorn(setup_path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError as exc:
        return ("porta.service ExecStart", resultado.indeterminavel(f"nao consegui ler unit ou {setup_path.name}: {exc}"))

    if not inst:
        return ("porta.service ExecStart", resultado.divergente(f"ExecStart uvicorn ausente em {u_path}"))
    if not decl:
        return ("porta.service ExecStart", resultado.indeterminavel(f"ExecStart uvicorn nao encontrado em {setup_path}"))

    fmt = lambda par: (f"--factory {par[1]}" if par[0] else par[1])
    if inst != decl:
        return (
            "porta.service ExecStart",
            resultado.divergente(
                f"unit no ar chama '{fmt(inst)}', mas deploy/{setup_path.name} declara '{fmt(decl)}' "
                f"(converja com sudo bash {setup_path} --so-units)"
            ),
        )
    return ("porta.service ExecStart", resultado.conforme())


def conferir_configuracao_porta(core_dir=None, python_porta=None):
    """Confere o schema de armario-de-chaves.yaml (4406.r21) e conector-do-tunel.yaml (4406.r4)."""
    from pathlib import Path as _Path

    prod = _Path(os.environ.get("PF_PROD_RAIZ") or PROD_RAIZ)
    arvore = _resolver_arvore_porta(prod, core_dir=core_dir)
    validador = arvore / "porta" / "configuracao.py"
    if not validador.is_file():
        return [
            ("armario-de-chaves.yaml (4406.r21)", resultado.indeterminavel(f"validador ausente em {arvore}")),
            ("conector-do-tunel.yaml (4406.r4)", resultado.indeterminavel(f"validador ausente em {arvore}")),
        ]

    py_cand = _Path(python_porta) if python_porta else (prod / "current" / "venv" / "porta" / "bin" / "python")
    py = str(py_cand) if py_cand.is_file() else sys.executable
    env = dict(os.environ)
    env["PYTHONPATH"] = str(arvore)

    conector_arq = arvore / "deploy" / "conector-do-tunel.yaml"
    if not conector_arq.is_file():
        conector_arq = arvore / "deploy" / "porta" / "conector-do-tunel.yaml"

    armario_arq = arvore / "deploy" / "armario-de-chaves.yaml"
    if not armario_arq.is_file():
        armario_arq = prod / "current" / "core" / "deploy" / "armario-de-chaves.yaml"

    itens = []
    alvos = (
        ("armario", armario_arq, "armario-de-chaves.yaml (4406.r21)"),
        ("conector", conector_arq, "conector-do-tunel.yaml (4406.r4)"),
    )
    for tipo, arq, rotulo in alvos:
        try:
            proc = subprocess.run(
                [py, "-m", "porta.configuracao", "validar", tipo, str(arq)],
                capture_output=True,
                text=True,
                env=env,
                timeout=15,
                check=False,
            )
        except OSError as exc:
            itens.append((rotulo, resultado.indeterminavel(f"falha ao chamar validador: {exc}")))
            continue
        if proc.returncode == 0:
            itens.append((rotulo, resultado.conforme()))
        else:
            detalhe = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip().splitlines()[0]
            itens.append((rotulo, resultado.divergente(detalhe)))
    return itens


# O leitor de atos e o juizo de cada citacao moram em bin/_lint/vocabulario.py (card
# #3153); `lint vocabulario` e esta classe chamam as mesmas funcoes.
from _lint.vocabulario import carregar_verbos_e_atos, julgar_citacao  # noqa: E402





def conferir_diagrama(alvo, como_json=False):
    import os
    import sys
    import json
    import urllib.request
    import urllib.error
    if not alvo or not os.path.isfile(alvo):
        msg = f"arquivo não encontrado: {alvo}"
        if como_json:
            print(json.dumps({"erro": msg}))
        else:
            print(f"erro: {msg}", file=sys.stderr)
        return 2

    # Kroki da casa
    # Endpoint padrao ou override
    # Pela porta PUBLICADA, nunca pelo IP do conteiner: o docker da conta e rootless e o IP
    # da rede do compose nao e roteavel do host («No route to host»). O compose
    # do conhecimento publica o kroki em 127.0.0.1:8095; `docker port` le o que estiver la.
    endpoint = os.environ.get("KROKI_URL")
    if not endpoint:
        rc_p, out_p, _ = sh(["docker", "port", "plataforma-wiki-kroki-1", "8000/tcp"])
        linha = out_p.splitlines()[0].strip() if rc_p == 0 and out_p.strip() else ""
        if linha:
            endpoint = "http://" + linha.replace("0.0.0.0:", "127.0.0.1:")
    if not endpoint:
        endpoint = "http://127.0.0.1:8095"
    
    ext = os.path.splitext(alvo)[1].lower()
    diagram_type = "mermaid" if ext == ".mmd" else "d2" if ext == ".d2" else None
    
    if not diagram_type:
        msg = f"extensão não suportada: {ext} (esperado: .mmd ou .d2)"
        if como_json:
            print(json.dumps({"erro": msg}))
        else:
            print(f"erro: {msg}", file=sys.stderr)
        return 2

    try:
        with open(alvo, "r", encoding="utf-8") as f:
            c = f.read()
    except Exception as e:
        msg = f"não foi possível ler {alvo}: {e}"
        if como_json:
            print(json.dumps({"erro": msg}))
        else:
            print(f"erro: {msg}", file=sys.stderr)
        return 2

    req = urllib.request.Request(f"{endpoint}/{diagram_type}/svg", data=c.encode("utf-8"), headers={"Content-Type": "text/plain"}, method="POST")
    itens = []
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            if response.status == 200:
                if not como_json:
                    print(f"diagrama: ok ({diagram_type})")
                itens.append((alvo, resultado.conforme()))
            else:
                msg = f"Kroki retornou status {response.status}"
                if not como_json:
                    print(f"erro na compilação: {msg}", file=sys.stderr)
                itens.append((alvo, resultado.divergente(msg)))
    except urllib.error.HTTPError as e:
        erro_msg = e.read().decode('utf-8', errors='replace')
        if not como_json:
            print(f"diagrama quebrado: {alvo}", file=sys.stderr)
            print(erro_msg, file=sys.stderr)
        itens.append((alvo, resultado.divergente(erro_msg)))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        # Kroki inalcancavel (conexao recusada, DNS, timeout de conexao) — nao
        # consegui olhar, nao e defeito no diagrama: indeterminavel.
        msg = f"nao consegui falar com o Kroki em {endpoint}: {e}"
        if not como_json:
            print(f"erro: {msg}", file=sys.stderr)
        itens.append((alvo, resultado.indeterminavel(msg)))
    except Exception as e:
        # falha inesperada falando com o Kroki: tambem nao e defeito confirmado
        # no diagrama — nao consegui olhar nunca vira conforme nem divergente
        # por padrao aqui.
        msg = f"falha ao falar com o Kroki em {endpoint}: {e}"
        if not como_json:
            print(f"erro: {msg}", file=sys.stderr)
        itens.append((alvo, resultado.indeterminavel(msg)))

    return resultado.relatorio("diagrama", alvo, itens, _sha_release(), como_json=como_json)


def conferir_vocabulario(alvo=None, como_json=False):
    """Varre `<verbo> <ato>` entre crases em dono.md, oficio.md, skills/*/SKILL.md
    e docs/spec_*.md e confere contra os atos listados por bin/<verbo>; ato
    inexistente sai como 'fora'."""
    repo_raiz = os.environ.get("PF_HARNESS_DIR")
    if not repo_raiz or not os.path.isdir(repo_raiz):
        cand = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))
        repo_raiz = cand if os.path.isdir(os.path.join(cand, "bin")) else HARNESS

    bin_dir = os.path.join(repo_raiz, "bin")
    if not os.path.isdir(bin_dir):
        bin_dir = BIN

    verbos, abertos = carregar_verbos_e_atos(bin_dir)

    candidatos = []
    if alvo:
        p = os.path.join(repo_raiz, alvo) if not os.path.isabs(alvo) else alvo
        if os.path.isfile(p):
            candidatos.append(p)
        else:
            print(f"conferir vocabulario: alvo '{alvo}' nao encontrado", file=sys.stderr)
            return 2
    else:
        padroes = [
            os.path.join(repo_raiz, "docs", "spec_*.md"),
            os.path.join(repo_raiz, "skills", "*", "SKILL.md"),
        ]
        for padrao in padroes:
            for achado in sorted(glob.glob(padrao)):
                if os.path.isfile(achado) and achado not in candidatos:
                    candidatos.append(achado)

    padrao_crase = re.compile(r"`([^`\n]+)`")
    fora = []
    ok_count = 0
    itens = []

    for arq in candidatos:
        rel = os.path.relpath(arq, repo_raiz)
        try:
            with open(arq, "r", encoding="utf-8", errors="replace") as fp:
                linhas = fp.readlines()
        except OSError as e:
            itens.append((rel, resultado.indeterminavel(f"nao consegui ler {rel}: {e}")))
            continue

        for num_linha, linha in enumerate(linhas, 1):
            for m in padrao_crase.finditer(linha):
                expr = m.group(1).strip()
                j = julgar_citacao(expr, verbos, abertos)  # bin/_lint/vocabulario.py
                if j is None:
                    continue
                v, ato, serve = j
                if serve:
                    ok_count += 1
                else:
                    fora.append({
                        "arquivo": rel,
                        "linha": num_linha,
                        "expressao": expr,
                        "verbo": v,
                        "ato": ato,
                    })
                    itens.append((f"{rel}:{num_linha}", resultado.divergente(
                        f"{rel}:{num_linha} — `{expr}`: verbo '{v}' nao serve ato '{ato}'"
                    )))

    itens.append((f"{ok_count} referencia(s) conferida(s)", resultado.conforme()))

    if not como_json and fora:
        print(f"conferir vocabulario: {len(fora)} fora:")
        for item in fora:
            print(f"  {item['arquivo']}:{item['linha']} — `{item['expressao']}`: verbo '{item['verbo']}' nao serve ato '{item['ato']}'")

    return resultado.relatorio("vocabulario", alvo, itens, _sha_release(), como_json=como_json)


# --- classe: jobs --------------------------------------------------------------
#
# Todo timer agendado no systemd --user da conta tem quem o declara, e o que ele roda
# vem da release. Os declarantes sao os que a casa ja tem, lidos do SERVIDO:
#   - harness  deploy-harness/instalar, lista UNITS (symlink em ~/.local/share)
#   - core     deploy/units-da-instancia.json: `units` (instala-units.sh, symlink) e
#              `_fora_deste_instalador` (setup-*.sh com sudo, copia em ~/.config)
#   - sistema  unit de pacote do SO, em /usr/lib/systemd/user ou /lib/systemd/user
#   - automacao unit com o cabecalho de automacao (lib/units.py) E ficha ativa do slug no
#              acervo, lida por `automacao listar --json`; os dois nomes, .timer e .service.
#              Cabecalho sem ficha e orfa; ficha de timer sem unit agendada diverge;
#              ficha ilegivel com unit de automacao na rodada e "nao consegui olhar"; sem unit de
#              automacao na rodada, so um aviso em stderr, o exit nao muda
# Nenhuma lista nova: a classe mede as que existem. Duas moradas e dois jeitos de
# instalar seguem como estao -- unificar e decisao.

# ENV_OPS, UNIT_SISTEMA, systemctl_show e declarantes_de_jobs moram em lib/units.py,
# que `bin/automacao` tambem le.


def conferir_jobs(alvo=None, como_json=False):
    """Um item por timer do systemd --user: declarado (manifesto, unit de automação com ficha
    ativa ou pacote do SO), da release, habilitado, sem falha na ultima execucao, e com
    o ambiente do porta quando chama verbo."""
    release = os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current")
    decl, esperados, faltas = units.declarantes_de_jobs(release)
    itens = [(f, resultado.indeterminavel(f)) for f in faltas]
    lidas = []

    def fichas_ativas():
        # uma consulta ao servico por rodada, e so quando alguem precisa
        if not lidas:
            lidas.append(units.fichas_de_automacao(BIN_IRMAOS))
        return lidas[0]

    houve_gerada = False                    # alguma unit da rodada tem o cabecalho gerado

    rc, out, err = sh(["systemctl", "--user", "list-units", "--type=timer", "--all",
                       "--plain", "--no-legend"])
    if rc != 0:
        itens.append(("(systemd --user)", resultado.indeterminavel(
            f"nao listei os timers: {(err or out or str(rc)).splitlines()[0]}")))
        return resultado.relatorio("jobs", alvo, itens, _sha_release(), como_json=como_json)
    timers = [l.split()[0] for l in out.splitlines() if l.strip()]

    for t in timers:
        if alvo and alvo not in (t, t[:-len(".timer")]):
            continue
        dt, e1 = units.systemctl_show(t, ["Unit", "FragmentPath", "UnitFileState", "ActiveState"])
        svc = (dt or {}).get("Unit", "")
        ds, e2 = units.systemctl_show(svc, ["FragmentPath", "ExecStart", "EnvironmentFiles",
                                       "WorkingDirectory", "Result"]) if svc else (None, "sem unit alvo")
        if e1 or e2:
            itens.append((t, resultado.indeterminavel(f"systemctl show: {e1 or e2}")))
            continue
        frag_t, frag_s = dt.get("FragmentPath", ""), ds.get("FragmentPath", "")
        de_sistema = frag_t.startswith(units.UNIT_SISTEMA) and frag_s.startswith(units.UNIT_SISTEMA)
        # unit de automacao: cabecalho no arquivo (onde quer que esteja) E ficha ativa do slug,
        # um nome por vez, para o .timer e para o .service
        geradas = [(n, units.eh_unit_gerada(units.le_unit(f))) for n, f in ((t, frag_t), (svc, frag_s))]
        if any(eh for _, eh in geradas):
            houve_gerada = True
            fichas, e_fichas = fichas_ativas()
            if e_fichas:
                itens.append((t, resultado.indeterminavel(f"nao li as fichas de automacao: {e_fichas}")))
                continue
            for nome, eh in geradas:
                slug = nome.rsplit(".", 1)[0]
                if eh and slug in fichas:
                    decl.setdefault(nome, f"automacao@{slug}")
        quem = "sistema (pacote do SO)" if de_sistema else decl.get(t)
        faltou = []
        if not quem:
            faltou.append("sem declarante: nem harness/instalar, nem core/units-da-instancia.json, nem unit de automacao com ficha ativa, nem pacote do sistema")
        elif svc not in decl and not de_sistema:
            faltou.append(f"{svc} sem declarante (o timer tem: {quem})")
        if not de_sistema:
            # link instalado aponta para o atalho estavel da release, pelo TEXTO (como
            # instala-units.sh compara): link direto para um <sha> fica velho na proxima
            # promocao; link para fora de /opt e unit servida de outro lugar
            for rot, frag in ((t, frag_t), (svc, frag_s)):
                if frag and os.path.islink(frag):
                    txt = os.readlink(frag)
                    if not txt.startswith(release.rstrip("/") + "/"):
                        faltou.append(f"{rot} e link para {txt}, fora do atalho estavel {release}")
            corpo = " ".join([ds.get("ExecStart", ""), ds.get("WorkingDirectory", "")])
            if RAIZ and (RAIZ.rstrip("/") + "/") in corpo + "/":
                faltou.append(f"{svc} roda da bancada ({RAIZ}), nao da release")
            # 4406.r2: porta.service não carrega EnvironmentFile e ENV_OPS é fóssil anterior à saída de OPS_AUTH_TOKEN.
        if dt.get("UnitFileState") != "enabled":
            faltou.append(f"{t} {dt.get('UnitFileState') or 'sem estado'}: nao sobe no boot")
        if ds.get("Result", "success") != "success":
            faltou.append(f"{svc}: ultima execucao {ds.get('Result')}")
        if faltou:
            itens.append((t, resultado.divergente("; ".join(faltou))))
        else:
            itens.append((f"{t}  [{quem}]", resultado.conforme()))

    if not alvo:
        for t in sorted(esperados - set(timers)):
            itens.append((t, resultado.divergente(f"declarado por {decl[t]} e nao agendado nesta conta")))
        # ficha ativa de gatilho timer promete uma unit agendada; manual nao promete nada
        fichas, e_fichas = fichas_ativas()
        if e_fichas and not houve_gerada:
            # sem unit de automacao na rodada, o servico de fichas fora do ar nao derruba a ronda do manifesto:
            # segue sem fichas, o aviso vai a stderr (o exit e os itens ficam como estao). Com unit de automacao,
            # cada timer dela ja saiu indeterminavel no laco acima: nunca ok mudo.
            print(f"release conferir jobs: aviso: nao li as fichas de automacao ({e_fichas}); sigo sem elas, "
                  "nenhuma unit de automacao na rodada", file=sys.stderr)
        for slug, ficha in sorted(fichas.items()):
            if ficha.get("trigger_tipo") == "timer" and f"{slug}.timer" not in timers:
                itens.append((f"{slug}.timer", resultado.divergente(
                    f"declarado por automacao@{slug} e nao agendado nesta conta")))

    return resultado.relatorio("jobs", alvo, itens, _sha_release(), como_json=como_json)


# --- classe: unit -----------------------------------------------------------

def _daemons_current():
    """current da árvore root:root de onde o leitor e o escritor rodam (DT #1388)."""
    return os.path.join(os.environ.get("PF_DAEMONS_RAIZ") or "/opt/platafirma-daemons", "current")


def _usar_arvore_de_daemons(*vars_de_producao):
    """A árvore de daemons vale quando foi apontada, ou quando ninguém apontou outra produção.

    Quem aponta a release ou a produção por variável (o teste, um host montado à parte) confere
    contra o que apontou, e não contra a árvore real deste host.
    """
    if os.environ.get("PF_DAEMONS_RAIZ"):
        return True
    return not any(os.environ.get(v) for v in vars_de_producao)


_SETUPS_UNIT_CHECK = {
    "leitor": ("leitor-escritor", "deploy/setup-leitor.sh"),
    "prior-secao": ("conhecimento", "rag/deploy/setup-prior-secao.sh"),
}


def conferir_unit(alvo=None, como_json=False):
    """Confere convergencia das units de conta instaladas por setup com `--check` sem root."""
    release = os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current")
    norm = alvo
    if norm:
        for suf in (".service", ".timer", ".path", ".socket"):
            if norm.endswith(suf):
                norm = norm[:-len(suf)]
                break
        if norm not in _SETUPS_UNIT_CHECK:
            msg = f"unit sem --check declarado: {alvo!r} (validas: {', '.join(sorted(_SETUPS_UNIT_CHECK))})"
            if como_json:
                print(json.dumps({"erro": msg}))
            else:
                uso(msg)
            return 2

    itens = []
    alvos = [norm] if norm else sorted(_SETUPS_UNIT_CHECK)
    for nome in alvos:
        familia, rel = _SETUPS_UNIT_CHECK[nome]
        script = os.path.join(release, familia, rel)
        if nome == "leitor" and _usar_arvore_de_daemons("PLATAFIRMA_RELEASE"):
            # Os daemons rodam da árvore root (DT #1388, #4515): confere-se o instalador dela.
            arvore = os.path.join(_daemons_current(), "leitor-escritor", rel)
            if os.path.isfile(arvore):
                script = arvore
        if not os.path.isfile(script):
            itens.append((nome, resultado.indeterminavel(f"setup ausente na release: {script}")))
            continue
        rc, out, err = units.sh(["bash", script, "--check"], timeout=60)
        if rc == 0:
            itens.append((nome, resultado.conforme()))
            continue
        linhas = [l.strip() for l in (out + "\n" + err).splitlines() if l.strip()]
        detalhe = "; ".join(linhas[:5]) or f"setup --check saiu {rc}"
        if rc == 1 and "nao consegui ler" not in detalhe.lower():
            itens.append((nome, resultado.divergente(detalhe)))
        else:
            itens.append((nome, resultado.indeterminavel(detalhe)))

    return resultado.relatorio("unit", alvo, itens, _sha_release(), como_json=como_json)


# --- classe: ontologia -----------------------------------------------------


def _olaria_chave():
    if os.environ.get("OLARIA_CHAVE"):
        return os.environ["OLARIA_CHAVE"].strip()
    caminho = os.path.join(INSTANCIA, "segredos", "olaria", "OLARIA_CHAVE")
    try:
        with open(caminho, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _linha_achado(e):
    return " · ".join([
        str(e.get("codigo", "?")),
        str(e.get("onde", "")),
        f"recebido: {e.get('recebido', '')}",
        f"regra: {e.get('regra', '')}",
        f"cura: {e.get('cura', '')}",
        f"proximo: {e.get('proximo', '')}",
    ])


def conferir_ontologia(alvo, como_json=False):
    alvo_invalido = (
        not alvo
        or not alvo.strip()
        or (":" in alvo and (not alvo.startswith(("estrato:", "capacidade:")) or not alvo.split(":", 1)[1].strip()))
    )
    if alvo_invalido:
        msg = "uso: conferir ontologia estrato:<slug> | capacidade:<slug> | <classe>"
        if como_json:
            print(json.dumps({"erro": msg}))
            return 2
        uso(msg)

    url = os.environ.get("OLARIA_URL", "http://127.0.0.1:8103").rstrip("/")
    chave = _olaria_chave()
    if not chave:
        itens = [(alvo, resultado.indeterminavel("chave de servico da Olaria ausente"))]
        return resultado.relatorio("ontologia", alvo, itens, _sha_release(), como_json=como_json)

    req = urllib.request.Request(
        f"{url}/raciocinar",
        data=json.dumps({"alvo": alvo}).encode("utf-8"),
        method="POST",
        headers={
            "X-Olaria-Chave": chave,
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "conferir-ontologia",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=110) as resp:
            status = resp.status
            corpo = json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as err:
        status = err.code
        try:
            corpo = json.loads(err.read().decode("utf-8") or "{}")
        except Exception:
            corpo = {"erro": str(err)}
        if status != 422:
            itens = [(alvo, resultado.indeterminavel(f"Olaria respondeu {status}: {corpo.get('erro') or corpo.get('motivos') or status}"))]
            return resultado.relatorio("ontologia", alvo, itens, _sha_release(), como_json=como_json)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as err:
        itens = [(alvo, resultado.indeterminavel(f"Olaria fora do ar: {err}"))]
        return resultado.relatorio("ontologia", alvo, itens, _sha_release(), como_json=como_json)

    if not corpo.get("pronto", True) or corpo.get("estado") == "fora-do-ar":
        motivos = "; ".join(corpo.get("motivos") or ["servico indisponivel"])
        itens = [(alvo, resultado.indeterminavel(motivos))]
        return resultado.relatorio("ontologia", alvo, itens, _sha_release(), como_json=como_json)

    classes = [str(c) for c in (corpo.get("classes") or [])]
    erros = [e for e in (corpo.get("erros") or []) if isinstance(e, dict)]
    avisos = [f"classes ({len(classes)}): {', '.join(classes)}" if classes else "nenhuma classe no alvo"]
    if corpo.get("estado") == "divergente" or erros or status == 422:
        por_classe = {c: [] for c in classes}
        sem_classe = []
        classes_set = set(classes)
        for e in erros:
            c = str(e.get("classe") or "").strip()
            if not c:
                onde = str(e.get("onde") or "")
                rec = str(e.get("recebido") or "").strip()
                if onde.startswith("/classes/"):
                    cand = onde[len("/classes/"):].split("/", 1)[0]
                    if cand in classes_set:
                        c = cand
                elif onde.startswith("/catalogo/"):
                    cand = onde[len("/catalogo/"):].split("/", 1)[0]
                    if cand in classes_set:
                        c = cand
                elif rec in classes_set:
                    c = rec
            if c and c in por_classe:
                por_classe[c].append(_linha_achado(e))
            else:
                sem_classe.append(_linha_achado(e))

        itens = []
        for c in classes:
            if por_classe[c]:
                itens.append((c, resultado.divergente("; ".join(por_classe[c]))))
            else:
                itens.append((c, resultado.conforme()))
        if sem_classe:
            itens.append((alvo, resultado.divergente("; ".join(sem_classe))))
        elif not itens:
            itens.append((alvo, resultado.divergente("divergencia na sonda")))
        return resultado.relatorio("ontologia", alvo, itens, _sha_release(), como_json=como_json, extra={"avisos": avisos})

    if not classes or corpo.get("estado") != "conforme":
        itens = [(alvo, resultado.indeterminavel("nenhuma classe no alvo"))]
        return resultado.relatorio("ontologia", alvo, itens, _sha_release(), como_json=como_json, extra={"avisos": avisos})

    itens = [(c, resultado.conforme()) for c in classes]
    return resultado.relatorio("ontologia", alvo, itens, _sha_release(), como_json=como_json, extra={"avisos": avisos})


def conferir_fossil(alvo=None, como_json=False):
    """Mede tudo o que sobra fora do uso da release no ar."""
    import importlib.machinery
    import importlib.util
    from pathlib import Path

    expurgo_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "expurgo"))
    loader = importlib.machinery.SourceFileLoader("pf_release_expurgo", expurgo_path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)

    fosseis, indeterminaveis = mod.diagnosticar_fosseis(
        prod_raiz=Path(PROD_RAIZ),
        instancia=Path(INSTANCIA),
        familia=alvo,
        incluir_imagens=(alvo is None),
    )
    itens = []
    if not fosseis and not indeterminaveis:
        categorias = ("raiz", "atalhos", "arvores", "venvs", "terceiros", "imagens") if alvo is None else (f"familia:{alvo}",)
        for cat in categorias:
            itens.append((cat, resultado.conforme()))
    else:
        for f in fosseis:
            itens.append((f"{f.categoria}: {f.caminho}", resultado.divergente(f.motivo)))
        for err in indeterminaveis:
            itens.append(("imagens", resultado.indeterminavel(err)))
    return resultado.relatorio("fossil", alvo, itens, _sha_release(), como_json=como_json)


_ESCRITOR_DIRETIVAS_SERVICE = (
    ("LimitCORE", "0"),
    ("MemoryMax", None),
    ("TasksMax", None),
    ("NoNewPrivileges", "yes"),
    ("ProtectSystem", "strict"),
    ("ProtectHome", "tmpfs"),
)
_ESCRITOR_DIRETIVAS_SOCKET = (
    ("SocketUser", "pf-escritor"),
    ("SocketGroup", "platafirma-escrita"),
    ("SocketMode", "0660"),
    ("MaxConnections", "32"),
)
_TETO_EXPOSICAO_ESCRITOR = 2.0


def _ler_diretivas_unit(caminho):
    campos = {}
    for linha in caminho.read_text(encoding="utf-8", errors="replace").splitlines():
        limpa = linha.strip()
        if not limpa or limpa.startswith("#") or limpa.startswith("[") or "=" not in limpa:
            continue
        chave, valor = limpa.split("=", 1)
        campos[chave.strip()] = valor.strip()
    return campos


def _extrair_exposicao_systemd(texto):
    m = re.search(r"Overall exposure level[^:]*:\s*([0-9]+(?:\.[0-9]+)?)", texto)
    if m:
        return float(m.group(1))
    m2 = re.search(r"([0-9]+(?:\.[0-9]+)?)\s+(?:SAFE|OK|MEDIUM|EXPOSED|UNSAFE)\b", texto)
    return float(m2.group(1)) if m2 else None


def _checar_diretivas_arquivo(caminho, rotulo, esperadas):
    if not caminho.is_file():
        return (rotulo, resultado.divergente(f"unidade ausente: {caminho}"))
    campos = _ler_diretivas_unit(caminho)
    faltas = []
    for chave, esperado in esperadas:
        atual = campos.get(chave)
        if atual is None or not atual:
            faltas.append(f"{chave} ausente")
        elif esperado is not None and atual != esperado:
            faltas.append(f"{chave}={atual} (esperado {esperado})")
    if faltas:
        return (rotulo, resultado.divergente("; ".join(faltas)))
    return (rotulo, resultado.conforme())


def conferir_escritor(
    alvo=None,
    *,
    como_json=False,
    setup_script=None,
    service_unit=None,
    socket_unit=None,
    socket_path=None,
    analyze_runner=None,
    teto_exposicao=_TETO_EXPOSICAO_ESCRITOR,
):
    """Confere unidades instaladas, tetos, exposição systemd e quadro saude do escritor único."""
    from pathlib import Path as _Path

    prod = _Path(os.environ.get("PF_PROD_RAIZ") or PROD_RAIZ)
    core = _Path(os.environ.get("PF_CORE_DIR") or (prod / "current" / "core"))
    le_dir = _Path(os.environ.get("PF_LEITOR_ESCRITOR_DIR") or (prod / "current" / "leitor-escritor"))
    # O escritor roda da árvore root (DT #1388, #4515): instalador e revisão se conferem nela.
    le_arvore = _Path(_daemons_current()) / "leitor-escritor"
    if _usar_arvore_de_daemons("PF_LEITOR_ESCRITOR_DIR", "PF_PROD_RAIZ") and le_arvore.exists():
        le_dir = le_arvore
    sys_units = _Path(os.environ.get("PF_SYSTEM_UNITS") or "/etc/systemd/system")
    if setup_script:
        setup = _Path(setup_script)
    elif (le_dir / "deploy" / "setup-escritor.sh").is_file():
        setup = le_dir / "deploy" / "setup-escritor.sh"
    else:
        setup = core / "deploy" / "setup-escritor.sh"
    svc_u = _Path(service_unit) if service_unit else (sys_units / "escritor.service")
    sock_u = _Path(socket_unit) if socket_unit else (sys_units / "escritor.socket")

    itens = []
    if not setup.is_file():
        itens.append(("instalador --check", resultado.indeterminavel(f"setup-escritor.sh ausente em {setup}")))
    else:
        proc = subprocess.run(
            ["bash", str(setup), "--check"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0:
            itens.append(("unidades instaladas", resultado.conforme()))
        else:
            det = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip().splitlines()[0]
            itens.append(("unidades instaladas", resultado.divergente(det)))

    itens.append(_checar_diretivas_arquivo(svc_u, "escritor.service tetos", _ESCRITOR_DIRETIVAS_SERVICE))
    itens.append(_checar_diretivas_arquivo(sock_u, "escritor.socket diretivas", _ESCRITOR_DIRETIVAS_SOCKET))

    if analyze_runner is not None:
        rc_an, out_an, err_an = analyze_runner()
    else:
        rc_an, out_an, err_an = sh(["systemd-analyze", "security", "escritor.service", "--no-pager"])
    nota = _extrair_exposicao_systemd(out_an or "") if rc_an == 0 else None
    if rc_an != 0 or nota is None:
        motivo = (err_an or out_an or f"systemd-analyze saiu {rc_an}").strip().splitlines()[0]
        itens.append(("exposicao systemd-analyze", resultado.indeterminavel(motivo)))
    elif nota > teto_exposicao:
        itens.append(
            (
                "exposicao systemd-analyze",
                resultado.divergente(f"exposicao {nota:.1f} acima do teto {teto_exposicao:.1f}"),
            )
        )
    else:
        itens.append(("exposicao systemd-analyze", resultado.conforme()))

    harness_rel = _Path(os.environ.get("PF_HARNESS_DIR") or (prod / "current" / "harness"))
    proprio_lib = _Path(__file__).resolve().parents[3] / "lib"
    for cand_lib in (harness_rel / "lib", proprio_lib):
        if (cand_lib / "cliente_io").is_dir() and str(cand_lib) not in sys.path:
            sys.path.insert(0, str(cand_lib))
            break
    from cliente_io.escritor import consultar_saude, socket_padrao
    from cliente_io.escritor_tipos import RecusaEscrita

    alvo_rev_rel = le_dir if le_dir.exists() else harness_rel
    if le_dir == le_arvore:
        rotulo_rev_rel = "a árvore de daemons"
        cura_rev = "o dono troca a árvore com deploy/setup-arvore-daemons.py --origens <clones>"
    else:
        rotulo_rev_rel = "current/leitor-escritor" if le_dir.exists() else "current/harness"
        cura_rev = "sudo systemctl restart escritor.service"
    sock_alvo = _Path(socket_path) if socket_path else socket_padrao()
    try:
        resp = consultar_saude(sock_alvo, timeout_s=2.0)
        if resp.get("ok"):
            itens.append(("soquete saude", resultado.conforme()))
            rel_escritor = _extrair_sha_daemon(resp) or str(resp.get("release") or "").strip()
            sha_current = _Path(os.path.realpath(str(alvo_rev_rel))).name if alvo_rev_rel.exists() else ""
            if sha_current and rel_escritor and rel_escritor != "local":
                if (
                    rel_escritor == sha_current
                    or sha_current.startswith(rel_escritor)
                    or rel_escritor.startswith(sha_current)
                ):
                    itens.append(("revisao em memoria", resultado.conforme()))
                else:
                    itens.append(
                        (
                            "revisao em memoria",
                            resultado.divergente(
                                f"escritor serve {rel_escritor[:7]} e {rotulo_rev_rel} esta em {sha_current[:7]} — {cura_rev}"
                            ),
                        )
                    )
            elif not rel_escritor:
                itens.append(("revisao em memoria", resultado.indeterminavel("quadro saude sem campo release")))
        else:
            itens.append(("soquete saude", resultado.divergente("quadro saude retornou ok=false")))
    except RecusaEscrita as exc:
        itens.append(("soquete saude", resultado.divergente(f"{exc.primeiro.codigo}: {exc.primeiro.recebido}")))

    return resultado.relatorio("escritor", alvo or "escritor", itens, _sha_release(), como_json=como_json)


def main(argv):
    # --ajuda UNIVERSAL, sem efeito colateral: varre
    # todos os argumentos antes do despacho; nenhuma classe chega a rodar. --help/--ajuda sai 0.
    if any(x in ("--ajuda", "--help", "-h") for x in argv[1:]):
        uso(exit_code=0)
    como_json = "--json" in argv
    if como_json:
        argv = [a for a in argv if a != "--json"]
    if len(argv) < 2:
        if como_json:
            print(json.dumps({"erro": "uso: conferir <classe> [alvo] [--json]"}))
        uso()
    classe, alvo = argv[1], (argv[2] if len(argv) > 2 else None)
    if classe in CLASSES_ABERTAS:
        if como_json:
            print(json.dumps({
                "erro": f"classe {classe!r} e conhecida e ainda nao tem implementacao: {CLASSES_ABERTAS[classe]}",
            }))
        else:
            print(f"classe {classe!r} e conhecida e ainda nao tem implementacao: {CLASSES_ABERTAS[classe]}")
            print("nao confundir ausencia de implementacao com conformidade.")
        return 2
    if classe == "servico":
        return conferir_servico(alvo, como_json=como_json)
    if classe == "verbo":
        return conferir_verbo(alvo, como_json=como_json)
    if classe == "cabecalho":
        # `cabecalho` foi nome desta classe por um dia: responde, com aviso
        print("conferir: a classe `cabecalho` voltou a se chamar `verbo`; use "
              "`release conferir verbo`", file=sys.stderr)
        return conferir_verbo(alvo, como_json=como_json)
    if classe == "procedencia":
        return conferir_procedencia(alvo, como_json=como_json)
    if classe == "repo":
        if alvo == "--staged":
            return conferir_repo(None, staged=True, como_json=como_json)
        return conferir_repo(alvo, como_json=como_json)
    if classe == "ferramental":
        return conferir_ferramental(alvo, como_json=como_json)
    if classe == "commit":
        return conferir_commit(alvo, como_json=como_json)
    if classe == "arranque":
        if alvo == "--staged":
            return conferir_arranque(None, staged=True, como_json=como_json)
        return conferir_arranque(alvo, como_json=como_json)
    if classe == "superficie":
        caso = "conectores"
        if "--caso" in argv:
            i = argv.index("--caso")
            if len(argv) > i + 1:
                caso = argv[i + 1]
                argv = [a for idx, a in enumerate(argv) if idx not in (i, i + 1)]
            else:
                if como_json:
                    print(json.dumps({"erro": "uso: conferir superficie [--caso <caso>]"}))
                else:
                    uso("uso: conferir superficie [--caso conectores|descricao]")
                return 2

        alvo_superficie = argv[2] if len(argv) > 2 else None
        if caso == "conectores":
            if alvo_superficie == "--staged" or "--staged" in argv:
                return conferir_superficie(None, staged=True, como_json=como_json)
            return conferir_superficie(alvo_superficie, como_json=como_json)
        elif caso == "descricao":
            return conferir_superficie_descricao(alvo_superficie, como_json=como_json)
        elif caso == "credencial":
            msg = "caso 'credencial' e conhecido e fica fora deste release (caso 2)"
            if como_json:
                print(json.dumps({"erro": msg}))
            else:
                print(msg, file=sys.stderr)
            return 2
        else:
            msg = f"caso desconhecido para superficie: {caso!r} (esperado: conectores ou descricao)"
            if como_json:
                print(json.dumps({"erro": msg}))
            else:
                uso(msg)
            return 2
    if classe == "front":
        return conferir_front(alvo, como_json=como_json)
    if classe == "existe":
        return conferir_existe(alvo, argv[3] if len(argv) > 3 else None,
                               como_json=como_json)
    if classe == "alcance":
        return conferir_alcance(alvo, argv[3] if len(argv) > 3 else None,
                                como_json=como_json)
    if classe == "pdp":
        return conferir_pdp(alvo, como_json=como_json)
    if classe == "vocabulario":
        return conferir_vocabulario(alvo, como_json=como_json)
    if classe == "diagrama":
        return conferir_diagrama(alvo, como_json=como_json)
    if classe == "skill":
        servido = None
        if "--servido" in argv:
            i = argv.index("--servido")
            servido = argv[i + 1] if len(argv) > i + 1 else None
            if alvo == "--servido":
                alvo = None
        return conferir_skill(alvo, servido, como_json=como_json)
    if classe == "card":
        return conferir_card(alvo, como_json=como_json)
    if classe == "jobs":
        return conferir_jobs(alvo, como_json=como_json)
    if classe == "unit":
        return conferir_unit(alvo, como_json=como_json)
    if classe == "acervo":
        import predicados_acervo
        return predicados_acervo.conferir_acervo(alvo, _sha_release(), como_json=como_json)
    if classe == "dependencias":
        # o rol do que as travas resolvem, lido da arvore servida de cada familia
        import dependencias
        registro = os.environ.get("PLATAFIRMA_VENVS") or os.path.join(HARNESS, "registro", "venvs.json")
        md_para = None
        if "--md-para" in argv:
            i = argv.index("--md-para")
            md_para = argv[i + 1] if len(argv) > i + 1 else None
            if not md_para:
                print("uso: conferir dependencias [<stack>] [--avisos] [--md-para <arquivo.md>] [--json]", file=sys.stderr)
                return 2
            if alvo == "--md-para":
                alvo = None
        avisos = "--avisos" in argv
        if alvo == "--avisos":
            alvo = None
        return dependencias.conferir(alvo, como_json, _sha_release(), registro, PROD_RAIZ,
                                     md_para=md_para, raiz_permitida=RAIZ, harness=HARNESS,
                                     avisos=avisos)
    if classe == "sessao-orfa":
        import sessao_orfa
        return sessao_orfa.conferir(alvo, como_json=como_json, sha_release=_sha_release())
    if classe == "copia":
        # toda materializacao viva tem declaracao de copia, por substrato (balde, banco, indice)
        import copia
        return copia.conferir_copia(alvo, _sha_release(), como_json=como_json)
    if classe == "ontologia":
        return conferir_ontologia(alvo, como_json=como_json)
    if classe == "escritor":
        return conferir_escritor(alvo, como_json=como_json)
    if classe == "fossil":
        return conferir_fossil(alvo, como_json=como_json)
    if como_json:
        print(json.dumps({"erro": f"classe desconhecida: {classe}"}))
    uso(f"classe desconhecida: {classe}")


if __name__ == "__main__":
    if os.path.basename(sys.argv[0]) == "conferir-servido":
        print("aviso: `conferir-servido` foi absorvido por `conferir servico` e sai do PATH "
              "no proximo ciclo.\n", file=sys.stderr)
        sys.exit(conferir_servico(sys.argv[1] if len(sys.argv) > 1 else None))
    sys.exit(main(sys.argv))
