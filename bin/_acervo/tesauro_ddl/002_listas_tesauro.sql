-- 002_listas_tesauro.sql
-- Banco: acervo (PostgreSQL 18.7, contêiner rag-extractor-pg)
-- Listas organizadoras do tesauro como tabelas de dado com definição escrita,
-- tabela de referência candidata_raiz (68 disciplinas e 70 ofícios da destilação de 05/12/2026)
-- e chaves estrangeiras das tabelas base para as listas.
-- Sem BEGIN/COMMIT internos.

CREATE TABLE IF NOT EXISTS tesauro.raia (
    chave text PRIMARY KEY CHECK (btrim(chave) <> ''),
    pergunta text NOT NULL CHECK (btrim(pergunta) <> ''),
    definicao text NOT NULL CHECK (btrim(definicao) <> '')
);

INSERT INTO tesauro.raia (chave, pergunta, definicao) VALUES
    ('saber',
     'Onde o mundo acadêmico ensina e pesquisa isto?',
     'Raia do mundo acadêmico que organiza os conceitos pela estrutura de ensino, pesquisa e titulação.'),
    ('pratica',
     'Que espaço de problema se resolve com isto?',
     'Raia do mundo profissional que organiza os conceitos pela especialização, saber agir e saber fazer reconhecidos pelo mercado.')
ON CONFLICT (chave) DO UPDATE
SET pergunta = EXCLUDED.pergunta,
    definicao = EXCLUDED.definicao;

CREATE TABLE IF NOT EXISTS tesauro.papel (
    chave text PRIMARY KEY CHECK (btrim(chave) <> ''),
    raia text NOT NULL REFERENCES tesauro.raia(chave),
    degrau smallint NOT NULL CHECK (degrau BETWEEN 1 AND 3),
    definicao text NOT NULL CHECK (btrim(definicao) <> ''),
    criterio text NOT NULL CHECK (btrim(criterio) <> ''),
    teste text NOT NULL CHECK (btrim(teste) <> ''),
    UNIQUE (raia, degrau)
);

INSERT INTO tesauro.papel (chave, raia, degrau, definicao, criterio, teste) VALUES
    ('disciplina',
     'saber',
     1,
     'Comunidade acadêmica que titula pessoas em um domínio do saber e se reproduz institucionalmente.',
     'Possui diploma, programa ou departamento, associação e periódicos próprios, e consta na lista fechada decidida pelo dono.',
     'Alguém se apresenta como formado, mestre ou doutor em X.'),
    ('campo',
     'saber',
     2,
     'Recorte dentro de uma disciplina com objeto, método e comunidade próprios, sem titular sozinho.',
     'Exerce-se diante de um conceito que exerce disciplina na raia do saber, com sociedade, evento ou linha de pesquisa própria.',
     'Aparece no currículo como área de atuação ou linha de pesquisa, e o título sai na disciplina.'),
    ('especialidade',
     'saber',
     3,
     'Tema que se ensina ou se pesquisa como unidade, com ementa ou especialista, usando o método do campo.',
     'Exerce-se diante de um conceito que exerce campo na raia do saber, sem método separado do campo.',
     'Aparece como especialidade ou como tema de uma ementa.'),
    ('oficio',
     'pratica',
     1,
     'Especialização de alto nível com que o mercado reconhece um especialista e que reúne várias competências.',
     'Reúne múltiplas competências sob um nome reconhecido no mercado e consta na lista fechada decidida pelo dono.',
     'O especialista se apresenta com esse nome no perfil profissional e as vagas o procuram por ele.'),
    ('competencia',
     'pratica',
     2,
     'Saber agir que um ofício reúne com outros para entregar resultado diante de situação nova.',
     'Exerce-se diante de um conceito que exerce ofício na raia da prática e responde a uma classe de problemas combinando habilidades e conhecimento.',
     'Aparece na vaga ou no perfil como uma das coisas que o especialista faz, e sozinha não dá nome a especialista.'),
    ('habilidade',
     'pratica',
     3,
     'Saber fazer que executa uma tarefa definida, com método ou instrumento, e se mostra fazendo.',
     'Exerce-se diante de um conceito que exerce competência na raia da prática e pode atravessar competências.',
     'Dá para pedir a tarefa a alguém e conferir o resultado.')
ON CONFLICT (chave) DO UPDATE
SET raia = EXCLUDED.raia,
    degrau = EXCLUDED.degrau,
    definicao = EXCLUDED.definicao,
    criterio = EXCLUDED.criterio,
    teste = EXCLUDED.teste;

CREATE TABLE IF NOT EXISTS tesauro.familia (
    chave text PRIMARY KEY CHECK (btrim(chave) <> ''),
    pergunta text NOT NULL CHECK (btrim(pergunta) <> ''),
    definicao text NOT NULL CHECK (btrim(definicao) <> '')
);

INSERT INTO tesauro.familia (chave, pergunta, definicao) VALUES
    ('teoria',
     'Isto explica por que algo acontece?',
     'Conceito que descreve ou explica mecanismos, leis, modelos mentais ou fenômenos observados no domínio.'),
    ('metodo',
     'Quem pratica executa isto?',
     'Conceito que nomeia prática, técnica ou procedimento executado em passos por quem atua no campo.'),
    ('tecnologia',
     'Quem pratica usa ou segue isto para fazer o trabalho?',
     'Conceito que nomeia instrumento, linguagem, plataforma, protocolo ou artefato técnico usado na execução do trabalho.'),
    ('principio',
     'Isto orienta o que preferir quando se decide, sem dizer o passo?',
     'Conceito que orienta escolhas e se cumpre em graus conforme o peso do caso, sem prescrever sequência de passos.'),
    ('prova',
     'Isto trata de demonstrabilidade, prova ou contraprova?',
     'Conceito ligado a evidência, métrica, sinal de verificação ou contraexemplo usado para demonstrar ou refutar um resultado.')
ON CONFLICT (chave) DO UPDATE
SET pergunta = EXCLUDED.pergunta,
    definicao = EXCLUDED.definicao;

CREATE TABLE IF NOT EXISTS tesauro.natureza (
    chave text PRIMARY KEY CHECK (btrim(chave) <> ''),
    definicao text NOT NULL CHECK (btrim(definicao) <> '')
);

INSERT INTO tesauro.natureza (chave, definicao) VALUES
    ('processo',
     'Atividade ou ação intencional executada por agente no tempo com objetivo ou transformação definida.'),
    ('disposicao',
     'Capacidade, propriedade, qualidade ou tendência inerente a um portador que se manifesta em determinadas condições.'),
    ('modelo',
     'Representação, artefato informacional, especificação, esquema ou estrutura simbólica construída para descrever ou operar algo.'),
    ('fenomeno',
     'Ocorrência, efeito, risco ou regularidade observada no mundo sem ser executada como procedimento intencional.')
ON CONFLICT (chave) DO UPDATE
SET definicao = EXCLUDED.definicao;

CREATE TABLE IF NOT EXISTS tesauro.estatuto (
    chave text PRIMARY KEY CHECK (btrim(chave) <> ''),
    definicao text NOT NULL CHECK (btrim(definicao) <> '')
);

INSERT INTO tesauro.estatuto (chave, definicao) VALUES
    ('instituido',
     'Termo cuja definição emana de ato normativo, norma técnica oficial ou autoridade formal que o institui.'),
    ('doutrinario',
     'Termo consolidado por literatura científica, doutrina técnica, manuais de referência ou consenso de comunidade especialista.'),
    ('natural',
     'Termo de uso corrente ou descritivo de fenômeno empírico sem ato formal de instituição nem doutrina fechada.')
ON CONFLICT (chave) DO UPDATE
SET definicao = EXCLUDED.definicao;

CREATE TABLE IF NOT EXISTS tesauro.garantia (
    chave text PRIMARY KEY CHECK (btrim(chave) <> ''),
    definicao text NOT NULL CHECK (btrim(definicao) <> '')
);

INSERT INTO tesauro.garantia (chave, definicao) VALUES
    ('literaria',
     'Evidência de uso e definição do termo em obra independente da literatura do campo.'),
    ('praxis',
     'Evidência de uso recorrente na prática operacional, em buscas reais ou em demandas documentadas.'),
    ('cultural',
     'Evidência de uso consolidado na cultura profissional ou no vocabulário corrente da comunidade.'),
    ('propria',
     'Termo assumido por decisão explícita e registrada do dono ou da autoridade do tesauro, sem equivalência externa direta.')
ON CONFLICT (chave) DO UPDATE
SET definicao = EXCLUDED.definicao;

CREATE TABLE IF NOT EXISTS tesauro.tipo_ligacao (
    chave text PRIMARY KEY CHECK (btrim(chave) <> ''),
    leitura text NOT NULL CHECK (btrim(leitura) <> ''),
    categoria text NOT NULL CHECK (categoria IN ('pai', 'lateral', 'propria')),
    simetrica boolean NOT NULL,
    exige_frase boolean NOT NULL,
    definicao text NOT NULL CHECK (btrim(definicao) <> '')
);

INSERT INTO tesauro.tipo_ligacao (chave, leitura, categoria, simetrica, exige_frase, definicao) VALUES
    ('generica',
     'A fica embaixo de B',
     'pai',
     false,
     false,
     'Única ligação hierárquica de pai; cobre tipo, parte e caso único quando a busca pelo pai deve trazer quase todas as obras do filho.'),
    ('travessia',
     'A atravessa para B',
     'lateral',
     true,
     true,
     'Ligação simétrica entre galhos ou raias distintos que a prática reúne sem relação de pai.'),
    ('instrumental',
     'A é meio de fazer B',
     'lateral',
     false,
     true,
     'Ligação dirigida em que o conceito de origem serve de meio ou instrumento para realizar o conceito de destino.'),
    ('aferidora',
     'A afere B',
     'lateral',
     false,
     true,
     'Ligação dirigida em que o conceito de origem mede, testa ou prova o conceito de destino.'),
    ('explica',
     'A explica B',
     'lateral',
     false,
     true,
     'Ligação dirigida em que um conceito, em geral teórico, explica o efeito ou fenômeno nomeado pelo outro.'),
    ('disjunta',
     'A exclui B',
     'propria',
     true,
     true,
     'Ligação simétrica de exclusão mútua que separa homônimos ou pares incompatíveis para a busca não misturá-los.')
ON CONFLICT (chave) DO UPDATE
SET leitura = EXCLUDED.leitura,
    categoria = EXCLUDED.categoria,
    simetrica = EXCLUDED.simetrica,
    exige_frase = EXCLUDED.exige_frase,
    definicao = EXCLUDED.definicao;

CREATE TABLE IF NOT EXISTS tesauro.tipo_lastro (
    chave text PRIMARY KEY CHECK (btrim(chave) <> ''),
    o_que_registra text NOT NULL CHECK (btrim(o_que_registra) <> ''),
    definicao text NOT NULL CHECK (btrim(definicao) <> '')
);

INSERT INTO tesauro.tipo_lastro (chave, o_que_registra, definicao) VALUES
    ('adota',
     'A obra emprega o conceito como formulado.',
     'A obra usa e sustenta o conceito com o sentido adotado no verbete.'),
    ('adapta',
     'A obra ajusta o alcance ou a aplicação do conceito.',
     'A obra reformula, especializa ou adapta o conceito a um contexto específico mantendo sua identidade.'),
    ('sintetiza',
     'A obra reúne e organiza formulações anteriores do conceito.',
     'A obra consolida literatura prévia sobre o conceito em síntese de referência.'),
    ('propoe',
     'A obra introduz ou cunha o conceito.',
     'A obra propõe originalmente o termo, o modelo ou a distinção que funda o conceito.'),
    ('contesta',
     'A obra critica, limita ou refuta o conceito.',
     'A obra apresenta crítica, contraexemplo ou contestação relevante ao conceito ou a sua aplicabilidade.'),
    ('padroniza',
     'A obra fixa como o conceito se cumpre, com conformidade verificável por adesão.',
     'Norma técnica, especificação ou guia que estabelece requisitos do conceito; quem adere pode estar conforme ou não conforme.'),
    ('institui',
     'A obra cria o conceito ou fixa seu sentido com força obrigatória.',
     'Lei, ato normativo ou decisão de tribunal que institui o conceito ou o regime em que ele vale, obrigando sem depender de adesão.')
ON CONFLICT (chave) DO UPDATE
SET o_que_registra = EXCLUDED.o_que_registra,
    definicao = EXCLUDED.definicao;

CREATE TABLE IF NOT EXISTS tesauro.candidata_raiz (
    id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    raia text NOT NULL REFERENCES tesauro.raia(chave),
    ordem smallint NOT NULL CHECK (ordem > 0),
    nome text NOT NULL CHECK (btrim(nome) <> ''),
    bloco text NOT NULL CHECK (btrim(bloco) <> ''),
    fonte text NOT NULL CHECK (btrim(fonte) <> ''),
    camada text NOT NULL CHECK (camada IN ('nucleo', 'subnivel', 'terciaria', 'fora')),
    nota text,
    UNIQUE (raia, nome)
);

COMMENT ON TABLE tesauro.candidata_raiz IS
    'Referência completa das 68 candidatas a disciplina (saber) e 70 candidatas a ofício (prática) destiladas em 05/12/2026.';

INSERT INTO tesauro.candidata_raiz (raia, ordem, nome, bloco, fonte, camada, nota) VALUES
    -- Raia do saber: 68 candidatas a disciplina
    ('saber', 1, 'Matemática', 'Ciências Exatas, da Terra e Computação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Separada de Estatística na destilação; raiz única com Probabilidade e Estatística inteira embaixo.'),
    ('saber', 2, 'Probabilidade e Estatística', 'Ciências Exatas, da Terra e Computação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Separada de Matemática na destilação; pendura inteira embaixo de Matemática mantendo verbete próprio.'),
    ('saber', 3, 'Ciência da Computação', 'Ciências Exatas, da Terra e Computação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Única no saber; Engenharia de Software, IA, Dados e Segurança ficam em campo e abrem em ofícios na prática.'),
    ('saber', 4, 'Física', 'Ciências Exatas, da Terra e Computação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 5, 'Astronomia', 'Ciências Exatas, da Terra e Computação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 6, 'Química', 'Ciências Exatas, da Terra e Computação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 7, 'Geociências', 'Ciências Exatas, da Terra e Computação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', 'Geologia, Geofísica, Meteorologia, Geodésia.'),
    ('saber', 8, 'Oceanografia', 'Ciências Exatas, da Terra e Computação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 9, 'Ciências Ambientais', 'Ciências Exatas, da Terra e Computação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 10, 'Ciências Biológicas', 'Ciências Biológicas e Biotecnologia', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', 'Absorve como campos: Genética, Botânica, Zoologia, Ecologia, Morfologia, Fisiologia, Bioquímica, Biofísica, Farmacologia, Imunologia, Microbiologia, Parasitologia e Biodiversidade.'),
    ('saber', 11, 'Biotecnologia', 'Ciências Biológicas e Biotecnologia', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 12, 'Neurociência', 'Ciências Biológicas e Biotecnologia', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Tema fatiado nas fontes entre Biologia, Medicina e Psicologia; camada pessoal.'),
    ('saber', 13, 'Engenharia Civil', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 14, 'Engenharia Mecânica', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 15, 'Engenharia Elétrica', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', 'Inclui Eletrônica e Microeletrônica como campos.'),
    ('saber', 16, 'Engenharia Química', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 17, 'Engenharia de Materiais e Metalúrgica', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', 'Inclui Ciência dos Materiais.'),
    ('saber', 18, 'Engenharia de Produção', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 19, 'Engenharia Ambiental e Sanitária', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 20, 'Engenharia de Minas', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 21, 'Engenharia Aeroespacial', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 22, 'Engenharia Naval e Oceânica', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 23, 'Engenharia Nuclear', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 24, 'Engenharia Biomédica', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 25, 'Engenharia de Energia', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 26, 'Engenharia de Transportes', 'Engenharias e Tecnologias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 27, 'Medicina', 'Ciências da Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 28, 'Odontologia', 'Ciências da Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 29, 'Farmácia', 'Ciências da Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 30, 'Enfermagem', 'Ciências da Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 31, 'Nutrição', 'Ciências da Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Camada pessoal; veste disciplina e ofício.'),
    ('saber', 32, 'Saúde Coletiva', 'Ciências da Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 33, 'Fisioterapia e Terapia Ocupacional', 'Ciências da Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Camada pessoal; veste disciplina e ofício como Fisioterapia.'),
    ('saber', 34, 'Fonoaudiologia', 'Ciências da Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 35, 'Educação Física', 'Ciências da Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Camada pessoal.'),
    ('saber', 36, 'Agronomia', 'Ciências Agrárias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', 'Inclui Engenharia Agrícola e Horticultura como campos.'),
    ('saber', 37, 'Medicina Veterinária', 'Ciências Agrárias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 38, 'Zootecnia', 'Ciências Agrárias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 39, 'Engenharia Florestal', 'Ciências Agrárias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 40, 'Engenharia de Pesca', 'Ciências Agrárias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 41, 'Ciência e Tecnologia de Alimentos', 'Ciências Agrárias', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 42, 'Direito', 'Ciências Sociais Aplicadas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Veste disciplina e ofício.'),
    ('saber', 43, 'Administração', 'Ciências Sociais Aplicadas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Separada de Contabilidade; na destilação de 05/12, Gestão veste disciplina e ofício e Administração fica como variante.'),
    ('saber', 44, 'Ciências Contábeis', 'Ciências Sociais Aplicadas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Separada de Administração; na destilação, Contabilidade veste disciplina e ofício e Ciências Contábeis fica como variante.'),
    ('saber', 45, 'Economia', 'Ciências Sociais Aplicadas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Entra o pedaço economia do setor público embaixo de Políticas Públicas.'),
    ('saber', 46, 'Arquitetura e Urbanismo', 'Ciências Sociais Aplicadas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', 'Inclui Planejamento Urbano e Regional como campo.'),
    ('saber', 47, 'Demografia', 'Ciências Sociais Aplicadas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 48, 'Ciência da Informação', 'Ciências Sociais Aplicadas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Absorve Biblioteconomia, Arquivologia e Museologia.'),
    ('saber', 49, 'Comunicação', 'Ciências Sociais Aplicadas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', 'Inclui Jornalismo como campo no saber; na prática Jornalismo é ofício próprio.'),
    ('saber', 50, 'Serviço Social', 'Ciências Sociais Aplicadas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 51, 'Design', 'Ciências Sociais Aplicadas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Desenho Industrial, Design de Produto/Gráfico/Moda/Interiores.'),
    ('saber', 52, 'Turismo', 'Ciências Sociais Aplicadas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 53, 'Filosofia', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Inclui Bioética como campo.'),
    ('saber', 54, 'Sociologia', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Pedaços sociologia das organizações (sob Gestão) e sociologia política (sob Ciência Política).'),
    ('saber', 55, 'Antropologia', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Pedaço antropologia política embaixo de Ciência Política.'),
    ('saber', 56, 'Arqueologia', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 57, 'História', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Pedaço história das instituições embaixo de Ciência Política.'),
    ('saber', 58, 'Geografia', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Pedaço geopolítica embaixo de Relações Internacionais.'),
    ('saber', 59, 'Psicologia', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Recebe aprendizagem (pedaço de Educação) embaixo.'),
    ('saber', 60, 'Educação', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Absorve Ensino e formação docente; pedaço aprendizagem entra embaixo de Psicologia.'),
    ('saber', 61, 'Ciência Política', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Separada de Relações Internacionais; recebe Relações Internacionais, sociologia política, antropologia política e história das instituições embaixo.'),
    ('saber', 62, 'Relações Internacionais', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Separada de Ciência Política na destilação; entra inteira sob Ciência Política, com geopolítica embaixo.'),
    ('saber', 63, 'Políticas Públicas', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Tema fatiado no CNPq entre Adm. Pública, Ciência Política, Direito Público e Finanças Públicas; veste disciplina e ofício.'),
    ('saber', 64, 'Estudos de Defesa e Inteligência', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Defesa CNPq/ISCED-F + ponto cego acadêmico de Inteligência; na destilação de 05/12 separa-se em Estudos de Defesa (saber) e Inteligência (veste os dois).'),
    ('saber', 65, 'Teologia e Ciências da Religião', 'Ciências Humanas e Estudos do Estado', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Camada pessoal.'),
    ('saber', 66, 'Linguística', 'Linguística, Letras e Artes', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Separada de Letras e Literatura.'),
    ('saber', 67, 'Letras e Literatura', 'Linguística, Letras e Artes', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('saber', 68, 'Artes', 'Linguística, Letras e Artes', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Artes Visuais, Música, Teatro, Dança, Cinema; camada pessoal.'),

    -- Raia da prática: 70 candidatas a ofício
    ('pratica', 1, 'Engenharia de Software', 'Tecnologia, dados e produto', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Recebe Qualidade de Software (QA) embaixo.'),
    ('pratica', 2, 'Qualidade de Software (QA)', 'Tecnologia, dados e produto', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Pendura inteira embaixo de Engenharia de Software.'),
    ('pratica', 3, 'Arquitetura de Tecnologia e Soluções', 'Tecnologia, dados e produto', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', NULL),
    ('pratica', 4, 'Infraestrutura, Nuvem e DevOps', 'Tecnologia, dados e produto', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', NULL),
    ('pratica', 5, 'Suporte e Serviços de TI', 'Tecnologia, dados e produto', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', NULL),
    ('pratica', 6, 'Segurança Cibernética e da Informação', 'Tecnologia, dados e produto', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', NULL),
    ('pratica', 7, 'Engenharia de Dados', 'Tecnologia, dados e produto', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', NULL),
    ('pratica', 8, 'Ciência de Dados e Analytics', 'Tecnologia, dados e produto', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', NULL),
    ('pratica', 9, 'Engenharia de IA e Machine Learning', 'Tecnologia, dados e produto', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Ponto cego nas fontes: só aparece como competência.'),
    ('pratica', 10, 'Gestão de Produto', 'Tecnologia, dados e produto', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Recebe Design de Produto e Experiência embaixo.'),
    ('pratica', 11, 'Design de Produto e Experiência (UX/UI)', 'Design, comunicação, mídia e informação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Entra inteira sob Gestão de Produto, com design visual de interface embaixo.'),
    ('pratica', 12, 'Design Gráfico, Visual e Industrial', 'Design, comunicação, mídia e informação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Entra o pedaço design visual de interface sob Design de Produto e Experiência.'),
    ('pratica', 13, 'Marketing e Publicidade', 'Design, comunicação, mídia e informação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Camada terciária ou pessoal.'),
    ('pratica', 14, 'Comunicação, Relações Públicas e Conteúdo', 'Design, comunicação, mídia e informação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 15, 'Jornalismo', 'Design, comunicação, mídia e informação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 16, 'Produção Audiovisual, Fotografia e Mídia', 'Design, comunicação, mídia e informação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 17, 'Gestão da Informação, Conhecimento e Biblioteconomia', 'Design, comunicação, mídia e informação', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', NULL),
    ('pratica', 18, 'Gestão Empresarial e Estratégia', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Absorvida por Gestão (veste disciplina e ofício), com estratégia embaixo.'),
    ('pratica', 19, 'Gestão de Projetos, Programas e Portfólio', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', NULL),
    ('pratica', 20, 'Gestão de Operações e Processos', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Entra inteira sob Gestão.'),
    ('pratica', 21, 'Administração e Secretariado', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Ofício próprio do trabalho administrativo, separado de Gestão.'),
    ('pratica', 22, 'Finanças e Investimentos', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Entra inteira sob Gestão.'),
    ('pratica', 23, 'Contabilidade e Tributação', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Camada terciária; unifica em Contabilidade (veste os dois) com tributação embaixo.'),
    ('pratica', 24, 'Auditoria, Riscos e Conformidade', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Entra inteira sob Gestão.'),
    ('pratica', 25, 'Bancos, Crédito e Seguros', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 26, 'Vendas e Desenvolvimento Comercial', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 27, 'Atendimento e Sucesso do Cliente', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 28, 'Recursos Humanos e Recrutamento', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Entra inteira sob Gestão, com treinamento e desenvolvimento embaixo.'),
    ('pratica', 29, 'Logística, Compras e Cadeia de Suprimentos', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Camada terciária ou pessoal.'),
    ('pratica', 30, 'Comércio e Varejo', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 31, 'Mercado Imobiliário', 'Negócios, finanças, operações e pessoas', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 32, 'Advocacia e Prática Jurídica', 'Direito, Estado, segurança e inteligência', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Absorvida por Direito (veste disciplina e ofício), com advocacia embaixo.'),
    ('pratica', 33, 'Gestão Pública e Políticas Públicas', 'Direito, Estado, segurança e inteligência', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Fatiado nas fontes; absorvida por Políticas Públicas (veste disciplina e ofício).'),
    ('pratica', 34, 'Inteligência', 'Direito, Estado, segurança e inteligência', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', 'Ponto cego / fatiado nas fontes; veste disciplina e ofício.'),
    ('pratica', 35, 'Segurança Pública e Policiamento', 'Direito, Estado, segurança e inteligência', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Pedaços gestão de segurança pública (sob Políticas Públicas) e inteligência de segurança pública (sob Inteligência).'),
    ('pratica', 36, 'Defesa e Operações Militares', 'Direito, Estado, segurança e inteligência', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Pedaços política de defesa (sob Políticas Públicas) e inteligência de defesa (sob Inteligência).'),
    ('pratica', 37, 'Segurança Patrimonial', 'Direito, Estado, segurança e inteligência', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 38, 'Segurança e Saúde no Trabalho', 'Direito, Estado, segurança e inteligência', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 39, 'Arquitetura e Urbanismo', 'Engenharias, arquitetura e indústria', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 40, 'Engenharia Civil e Construção', 'Engenharias, arquitetura e indústria', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 41, 'Engenharia Mecânica, Naval e Aeroespacial', 'Engenharias, arquitetura e indústria', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 42, 'Engenharia Elétrica, Eletrônica e Telecomunicações', 'Engenharias, arquitetura e indústria', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 43, 'Engenharia Química, de Materiais e de Energia', 'Engenharias, arquitetura e indústria', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 44, 'Engenharia Industrial e de Produção', 'Engenharias, arquitetura e indústria', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 45, 'Engenharia Ambiental e Sustentabilidade', 'Engenharias, arquitetura e indústria', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 46, 'Construção Civil e Acabamento', 'Engenharias, arquitetura e indústria', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 47, 'Mecânica, Manutenção e Eletromecânica', 'Engenharias, arquitetura e indústria', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 48, 'Operação Industrial e Manufatura', 'Engenharias, arquitetura e indústria', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 49, 'Medicina', 'Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 50, 'Enfermagem e Cuidados Clínicos', 'Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 51, 'Farmácia', 'Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 52, 'Odontologia', 'Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 53, 'Psicologia Clínica e Saúde Mental', 'Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 54, 'Fisioterapia, Terapia Ocupacional e Fonoaudiologia', 'Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Camada pessoal; unifica em Fisioterapia (veste os dois).'),
    ('pratica', 55, 'Nutrição e Dietética', 'Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Camada pessoal; unifica em Nutrição (veste os dois).'),
    ('pratica', 56, 'Saúde Pública e Gestão em Saúde', 'Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 57, 'Diagnóstico, Imagem e Laboratório', 'Saúde', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 58, 'Docência e Educação', 'Educação, pesquisa, social e cultura', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'subnivel', 'Entra o pedaço treinamento e desenvolvimento sob Recursos Humanos.'),
    ('pratica', 59, 'Pesquisa Científica e P&D', 'Educação, pesquisa, social e cultura', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'nucleo', NULL),
    ('pratica', 60, 'Serviço Social e Terceiro Setor', 'Educação, pesquisa, social e cultura', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 61, 'Artes, Música e Espetáculos', 'Educação, pesquisa, social e cultura', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 62, 'Tradução e Interpretação', 'Educação, pesquisa, social e cultura', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'terciaria', 'Camada terciária ou pessoal.'),
    ('pratica', 63, 'Esporte, Fitness e Recreação', 'Educação, pesquisa, social e cultura', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 64, 'Agronomia, Agropecuária e Silvicultura', 'Agro, extrativismo, transporte e serviços', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 65, 'Medicina Veterinária e Zootecnia', 'Agro, extrativismo, transporte e serviços', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 66, 'Mineração e Extração Mineral', 'Agro, extrativismo, transporte e serviços', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 67, 'Transporte, Aviação e Navegação', 'Agro, extrativismo, transporte e serviços', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 68, 'Gastronomia, Hotelaria, Turismo e Eventos', 'Agro, extrativismo, transporte e serviços', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 69, 'Estética, Beleza e Cuidados Pessoais', 'Agro, extrativismo, transporte e serviços', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL),
    ('pratica', 70, 'Conservação, Limpeza e Serviços Gerais', 'Agro, extrativismo, transporte e serviços', 'rs-d04f9fbb89f4418282c174762de6f313; 2026-12-05-4392-topo-catedras-e-oficios.md', 'fora', NULL)
ON CONFLICT (raia, nome) DO UPDATE
SET ordem = EXCLUDED.ordem,
    bloco = EXCLUDED.bloco,
    fonte = EXCLUDED.fonte,
    camada = EXCLUDED.camada,
    nota = EXCLUDED.nota;

-- Chaves estrangeiras das tabelas base para as listas organizadoras
ALTER TABLE tesauro.conceito
    DROP CONSTRAINT IF EXISTS conceito_familia_fkey,
    ADD CONSTRAINT conceito_familia_fkey FOREIGN KEY (familia) REFERENCES tesauro.familia(chave);

ALTER TABLE tesauro.conceito
    DROP CONSTRAINT IF EXISTS conceito_natureza_fkey,
    ADD CONSTRAINT conceito_natureza_fkey FOREIGN KEY (natureza) REFERENCES tesauro.natureza(chave);

ALTER TABLE tesauro.conceito
    DROP CONSTRAINT IF EXISTS conceito_estatuto_fkey,
    ADD CONSTRAINT conceito_estatuto_fkey FOREIGN KEY (estatuto) REFERENCES tesauro.estatuto(chave);

ALTER TABLE tesauro.rotulo
    DROP CONSTRAINT IF EXISTS rotulo_garantia_fkey,
    ADD CONSTRAINT rotulo_garantia_fkey FOREIGN KEY (garantia) REFERENCES tesauro.garantia(chave);

ALTER TABLE tesauro.exercicio
    DROP CONSTRAINT IF EXISTS exercicio_papel_fkey,
    ADD CONSTRAINT exercicio_papel_fkey FOREIGN KEY (papel) REFERENCES tesauro.papel(chave);

ALTER TABLE tesauro.ligacao
    DROP CONSTRAINT IF EXISTS ligacao_tipo_fkey,
    ADD CONSTRAINT ligacao_tipo_fkey FOREIGN KEY (tipo) REFERENCES tesauro.tipo_ligacao(chave);

ALTER TABLE tesauro.lastro
    DROP CONSTRAINT IF EXISTS lastro_tipo_fkey,
    ADD CONSTRAINT lastro_tipo_fkey FOREIGN KEY (tipo) REFERENCES tesauro.tipo_lastro(chave);

ALTER TABLE tesauro.evidencia
    DROP CONSTRAINT IF EXISTS evidencia_garantia_fkey,
    ADD CONSTRAINT evidencia_garantia_fkey FOREIGN KEY (garantia) REFERENCES tesauro.garantia(chave);
