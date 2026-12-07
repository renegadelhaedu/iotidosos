"""Registra (ou troca a chave de) um dispositivo autorizado a mandar POST /alerta.

Uso: python registrar_dispositivo.py --id esp32-casa1 --casa 1
Rode na mesma pasta do servidor, depois do migrar_whatsapp.py.
A chave é mostrada uma única vez; se perder, rode de novo para gerar outra.
"""
import argparse
import re
import secrets
import sys

from sqlalchemy import inspect

from database.dao import Session, engine
from database.models_db import DispositivoDB


def main():
    parser = argparse.ArgumentParser(description="Registra um dispositivo do Sentinela e gera a chave dele.")
    parser.add_argument("--id", required=True, help="id do dispositivo, ex.: esp32-casa1")
    parser.add_argument("--casa", required=True, help="número da casa que o dispositivo atende")
    args = parser.parse_args()

    # fullmatch e re.ASCII: "$" aceitaria "\n" no fim e "\d" aceitaria dígitos de outros alfabetos
    if not re.fullmatch(r"[a-z0-9-]{1,32}", args.id):
        parser.error("--id deve ter de 1 a 32 caracteres entre a-z, 0-9 e '-'")
    if not re.fullmatch(r"\d{1,4}", args.casa, re.ASCII):
        parser.error("--casa deve ser um número de 1 a 4 dígitos")

    if "dispositivos" not in inspect(engine).get_table_names():
        sys.exit("A tabela dispositivos não existe: rode antes  python migrar_whatsapp.py")

    # 32 bytes aleatórios em 64 caracteres hex; o dispositivo usa esse texto como chave do HMAC
    chave = secrets.token_hex(32)

    session = Session()
    try:
        dispositivo = session.get(DispositivoDB, args.id)
        if dispositivo is None:
            session.add(DispositivoDB(id=args.id, numero_casa=args.casa, chave=chave,
                                      ultimo_contador=0, ativo=True))
            acao = "registrado"
        else:
            # Chave nova recomeça o contador: o dispositivo regravado pode voltar a contar do 1
            dispositivo.numero_casa = args.casa
            dispositivo.chave = chave
            dispositivo.ultimo_contador = 0
            acao = "atualizado (chave antiga deixou de valer)"
            if not dispositivo.ativo:
                print("Atenção: este dispositivo está marcado como inativo e continuará recusado (401).")
        session.commit()
    finally:
        session.close()

    print(f"Dispositivo {args.id} {acao} para a casa {args.casa}.")
    print()
    print("Chave do dispositivo (mostrada só agora, copie e guarde):")
    print(chave)
    print()
    print(f"ESP32: cole a chave no firmware em DISPOSITIVO_CHAVE; o id do dispositivo é {args.id}.")
    print("balanco_mao.py: defina as variáveis de ambiente antes de rodar:")
    print(f"  SENTINELA_DISPOSITIVO={args.id}")
    print("  SENTINELA_CHAVE=<a chave acima>")


if __name__ == "__main__":
    main()
