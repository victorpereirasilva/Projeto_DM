"""
Projeto DM - Gerador do dataset simulado de atendimentos ambulatoriais

O case permite explicitamente o uso de dados simulados. Optamos por gerar
o dataset em vez de versionar um CSV de dezenas de megabytes no Git, o que
traz três vantagens:

  1. O repositório fica leve e auditável (o CSV entra no .gitignore)
  2. O volume é parametrizável — a mesma stack roda com 100 mil ou 10 milhões
     de linhas, o que permite demonstrar escalabilidade de verdade
  3. Os dados sensíveis são sintéticos por construção: nenhum dado pessoal
     real trafega pelo pipeline, mesmo em ambiente de desenvolvimento

O gerador mantém um CADASTRO DE PACIENTES: um conjunto fixo de pessoas, cada
uma com nome, CPF, contato, idade e município estáveis. Cada atendimento é
sorteado para um paciente desse cadastro, e não inventado do zero.

Isso não é detalhe de realismo. Sem cadastro, nome e CPF seriam sorteados a
cada linha e nenhum paciente se repetiria — o que tornaria falsa a afirmação
de que o mascaramento determinístico permite contar atendimentos por pessoa.
Com cadastro, o histórico existe de verdade: consultas_anteriores e
faltas_anteriores são contados da trajetória real de cada paciente, em ordem
cronológica, em vez de sorteados.

O domínio escolhido é saúde pública: prever quais pacientes faltam às
consultas ambulatoriais agendadas. É um problema real do SUS, tem dados pessoais
legítimos a proteger sob a LGPD e gera um alvo de classificação binária
bem definido.

Uso:
    python3 gerar_dataset.py                      # 150.000 linhas (padrão)
    python3 gerar_dataset.py --linhas 5000000     # volume de stress test
    python3 gerar_dataset.py --saida outro.csv
"""

import argparse
import csv
import random
from datetime import date, timedelta

# Semente fixa: o dataset é reproduzível entre execuções e entre máquinas
SEMENTE = 42

# -------------------------------------------------------------------
# VOCABULÁRIOS DE APOIO
# Nomes e domínios são fictícios; qualquer coincidência é casual e o
# dado é mascarado pelo pipeline antes de chegar à camada PROCESSED.
# -------------------------------------------------------------------

PRENOMES = [
    "Ana", "Bruno", "Carla", "Diego", "Elaine", "Fabio", "Gabriela", "Heitor",
    "Isabela", "Joao", "Karina", "Lucas", "Mariana", "Nelson", "Olivia",
    "Paulo", "Queila", "Rafael", "Sabrina", "Thiago", "Ursula", "Vinicius",
    "Wesley", "Ximena", "Yasmin", "Zeca", "Beatriz", "Caio", "Daniela", "Eduardo",
]

SOBRENOMES = [
    "Silva", "Santos", "Oliveira", "Souza", "Rodrigues", "Ferreira", "Alves",
    "Pereira", "Lima", "Gomes", "Costa", "Ribeiro", "Martins", "Carvalho",
    "Almeida", "Lopes", "Soares", "Fernandes", "Vieira", "Barbosa",
]

DOMINIOS = ["email.com", "provedor.com.br", "correio.net", "mail.com.br"]

# Municípios fictícios com a UF correspondente
MUNICIPIOS = [
    ("Santa Clara do Norte", "SP"), ("Vila Esperanca", "SP"),
    ("Porto Alegre do Campo", "RS"), ("Serra Verde", "MG"),
    ("Riacho Fundo", "BA"), ("Campo Novo", "PR"),
    ("Boa Vista do Sul", "SC"), ("Lagoa Grande", "PE"),
    ("Morro Alto", "GO"), ("Ponte Nova do Oeste", "MT"),
]

UNIDADES = [
    "UBS Central", "UBS Jardim Aurora", "UBS Sao Jorge", "Policlinica Municipal",
    "Hospital Regional", "Centro de Especialidades", "UBS Vila Nova",
    "Ambulatorio Universitario",
]

ESPECIALIDADES = [
    "Clinica Geral", "Cardiologia", "Dermatologia", "Ortopedia", "Pediatria",
    "Oftalmologia", "Ginecologia", "Endocrinologia", "Neurologia", "Psiquiatria",
]

TIPOS_CONSULTA = ["primeira_consulta", "retorno", "urgencia"]

CANAIS = ["aplicativo", "telefone", "presencial", "encaminhamento_ubs"]


def gera_cpf(rng):
    """Gera um CPF sintético formatado. Não valida dígito verificador
    de propósito: o dado nunca deve ser confundido com um CPF real."""
    numeros = [rng.randint(0, 9) for _ in range(11)]
    d = "".join(str(n) for n in numeros)
    return f"{d[0:3]}.{d[3:6]}.{d[6:9]}-{d[9:11]}"


def gera_telefone(rng):
    """Gera um telefone celular sintético formatado."""
    ddd = rng.choice([11, 21, 31, 41, 51, 61, 71, 81, 85, 91])
    return f"({ddd}) 9{rng.randint(1000, 9999)}-{rng.randint(1000, 9999)}"


def probabilidade_comparecimento(dias_espera, faltas_anteriores, distancia_km,
                                 tipo_consulta, idade):
    """Modela a chance de o paciente comparecer.

    Não é aleatório puro: o alvo depende das features de forma plausível,
    para que o modelo de Machine Learning tenha sinal real para aprender.

    Os coeficientes foram calibrados para produzir uma taxa de faltas
    em torno de 23%, dentro da faixa observada na literatura sobre consultas
    ambulatoriais da rede pública (tipicamente entre 20% e 30%). Um dataset
    com metade das consultas em falta seria fácil de modelar e implausível
    para qualquer pessoa que conheça o domínio.

    A base foi recalibrada de 0.99 para 0.90 quando o cadastro de pacientes
    entrou. Antes, faltas_anteriores era sorteado de 0 a 8 e puxava a taxa
    para baixo artificialmente; agora ele é contado do histórico real, começa
    em zero e cresce devagar, então a mesma base produzia só 14% de faltas.
    """
    p = 0.90

    # Quanto maior a espera entre o agendamento e a consulta, maior o no-show
    p -= min(dias_espera, 120) * 0.0015

    # Histórico de faltas é o preditor mais forte
    p -= min(faltas_anteriores, 8) * 0.032

    # Distância até a unidade pesa na decisão de comparecer
    p -= min(distancia_km, 60) * 0.0013

    # Urgência quase sempre comparece; retorno tem adesão melhor que a primeira
    if tipo_consulta == "urgencia":
        p += 0.10
    elif tipo_consulta == "retorno":
        p += 0.04

    # Idosos têm adesão maior; adultos jovens, menor
    if idade >= 60:
        p += 0.05
    elif idade <= 25:
        p -= 0.04

    # Mantém a probabilidade dentro de uma faixa realista
    return max(0.05, min(0.98, p))


def monta_cadastro(rng, quantidade):
    """Cria o cadastro de pacientes.

    Cada paciente tem identidade estável: nome, CPF, contato, idade e
    município não mudam entre atendimentos. É isso que faz o CPF identificar
    uma pessoa — e, por consequência, o que torna verdadeira a afirmação de
    que o mascaramento determinístico preserva a contagem por paciente.
    """

    cadastro = []

    for _ in range(quantidade):
        prenome = rng.choice(PRENOMES)
        sobrenome = rng.choice(SOBRENOMES)
        municipio, uf = rng.choice(MUNICIPIOS)

        cadastro.append({
            "nome": f"{prenome} {sobrenome}",
            "cpf": gera_cpf(rng),
            # ~2% dos cadastros sem contato, para exercitar a limpeza do ETL
            "email": (
                f"{prenome.lower()}.{sobrenome.lower()}{rng.randint(1, 999)}@{rng.choice(DOMINIOS)}"
                if rng.random() > 0.02 else ""
            ),
            "telefone": gera_telefone(rng) if rng.random() > 0.02 else "",
            "idade": rng.randint(1, 95),
            "municipio": municipio,
            "uf": uf,
            "distancia_km": round(rng.uniform(0.4, 75.0), 1),
        })

    return cadastro


def gerar(linhas, saida, semente=SEMENTE, pacientes=None):
    """Gera o arquivo CSV com o volume solicitado."""

    rng = random.Random(semente)

    # Janela de dois anos de atendimentos
    data_final = date(2026, 6, 30)
    data_inicial = data_final - timedelta(days=730)
    intervalo_dias = (data_final - data_inicial).days

    # Um paciente a cada ~6 atendimentos. A razão importa: muito alta e
    # ninguém repete, muito baixa e todo mundo vira paciente crônico.
    total_pacientes = pacientes or max(500, linhas // 6)
    cadastro = monta_cadastro(rng, total_pacientes)

    # Sorteia a qual paciente pertence cada atendimento, e quando ele ocorreu
    agenda = []
    for i in range(1, linhas + 1):
        agenda.append({
            "id": i,
            "paciente": rng.randrange(total_pacientes),
            "data": data_inicial + timedelta(days=rng.randint(0, intervalo_dias)),
            "especialidade": rng.choice(ESPECIALIDADES),
            "unidade": rng.choice(UNIDADES),
            "tipo": rng.choice(TIPOS_CONSULTA),
            "canal": rng.choice(CANAIS),
            "dias_espera": rng.randint(0, 180),
            "valor": round(rng.uniform(35.0, 4800.0), 2),
        })

    # Ordena por paciente e data: o histórico só faz sentido em ordem
    # cronológica, porque faltas_anteriores alimenta a chance de faltar de novo.
    agenda.sort(key=lambda a: (a["paciente"], a["data"]))

    historico = {}  # paciente -> [consultas, faltas]

    for a in agenda:
        consultas, faltas = historico.get(a["paciente"], (0, 0))
        pac = cadastro[a["paciente"]]

        prob = probabilidade_comparecimento(
            a["dias_espera"], faltas, pac["distancia_km"], a["tipo"], pac["idade"]
        )
        a["compareceu"] = 1 if rng.random() < prob else 0
        a["consultas_anteriores"] = consultas
        a["faltas_anteriores"] = faltas

        historico[a["paciente"]] = (
            consultas + 1,
            faltas + (0 if a["compareceu"] else 1),
        )

    # Volta à ordem de emissão, para o arquivo não sair agrupado por paciente
    agenda.sort(key=lambda a: a["id"])

    colunas = [
        "id_atendimento", "data_atendimento", "nome_paciente", "cpf", "email",
        "telefone", "municipio", "uf", "unidade_saude", "especialidade",
        "tipo_consulta", "canal_agendamento", "idade", "dias_espera",
        "distancia_km", "consultas_anteriores", "faltas_anteriores",
        "valor_procedimento", "compareceu",
    ]

    with open(saida, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(colunas)

        for a in agenda:
            pac = cadastro[a["paciente"]]
            writer.writerow([
                f"ATD{a['id']:09d}",
                a["data"].isoformat(),
                pac["nome"],
                pac["cpf"],
                pac["email"],
                pac["telefone"],
                pac["municipio"],
                pac["uf"],
                a["unidade"],
                a["especialidade"],
                a["tipo"],
                a["canal"],
                pac["idade"],
                a["dias_espera"],
                pac["distancia_km"],
                a["consultas_anteriores"],
                a["faltas_anteriores"],
                a["valor"],
                a["compareceu"],
            ])

    faltas_totais = sum(1 for a in agenda if not a["compareceu"])
    print(f"Dataset gerado: {saida} ({linhas} linhas, {total_pacientes} pacientes)")
    print(f"Taxa de faltas: {faltas_totais / linhas:.1%}")


if __name__ == "__main__":

    parser = argparse.ArgumentParser(
        description="Gera o dataset simulado de atendimentos ambulatoriais do Projeto DM"
    )
    parser.add_argument("--linhas", type=int, default=150_000,
                        help="Quantidade de registros a gerar (padrao: 150000)")
    parser.add_argument("--saida", type=str, default="dataset.csv",
                        help="Caminho do arquivo CSV de saida (padrao: dataset.csv)")
    parser.add_argument("--semente", type=int, default=SEMENTE,
                        help="Semente do gerador aleatorio (padrao: 42)")
    parser.add_argument("--pacientes", type=int, default=None,
                        help="Tamanho do cadastro de pacientes (padrao: linhas/6)")

    args = parser.parse_args()
    gerar(args.linhas, args.saida, args.semente, args.pacientes)
