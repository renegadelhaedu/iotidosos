from sqlalchemy import Column, Integer, String, DateTime, Boolean
from sqlalchemy.ext.declarative import declarative_base
from datetime import datetime

Base = declarative_base()

class PessoaDB(Base):

    __tablename__ = 'pessoas'

    id_pessoa = Column(Integer, primary_key=True)
    nome = Column(String)
    data_nascimento = Column(String)
    telefone = Column(String)
    telefone_emergencia = Column(String)
    # API key do CallMeBot do contato de emergência: é segredo, nunca vai para JSON, tela ou log.
    # A coluna antiga id_telegram continua no condominio.db já existente, só não é mais mapeada.
    callmebot_apikey = Column(String, nullable=True)
    historico_medico = Column(String)
    numero_casa = Column(String)

    def __repr__(self):
        return f"<PessoaDB(nome='{self.nome}', numero_casa='{self.numero_casa}')>"

class LogDB(Base):
    __tablename__ = 'logs'

    id_log = Column(Integer, primary_key=True)
    tipo_ocorrencia = Column(String)
    numero_casa = Column(String)
    descricao = Column(String)
    horario = Column(DateTime, default=datetime.now)

    def __repr__(self):
        return f"<LogDB(tipo_ocorrencia='{self.tipo_ocorrencia}', numero_casa='{self.numero_casa}', horario='{self.horario.strftime('%d/%m/%Y %H:%M:%S')}')>"


class DispositivoDB(Base):
    """Dispositivo autorizado a mandar POST /alerta (ESP32 ou balanco_mao.py).

    A chave é compartilhada com o dispositivo (HMAC), por isso fica guardada aqui;
    ultimo_contador impede que um alerta capturado seja reenviado (replay).
    """
    __tablename__ = 'dispositivos'

    id = Column(String, primary_key=True)
    numero_casa = Column(String, nullable=False)
    chave = Column(String, nullable=False)
    # NOT NULL: com NULL, "ultimo_contador < :c" nunca seria verdade e o dispositivo ficaria travado
    ultimo_contador = Column(Integer, nullable=False, default=0)
    ativo = Column(Boolean, nullable=False, default=True)


class OperadorDB(Base):
    """Quem pode entrar no painel. Criado e removido com criar_operador.py."""
    __tablename__ = 'operadores'

    id = Column(Integer, primary_key=True)
    # Sempre em minúsculas: o login compara sem diferenciar maiúsculas
    usuario = Column(String, nullable=False, unique=True)
    # Hash do Werkzeug (generate_password_hash, scrypt); a senha em si nunca é guardada
    senha_hash = Column(String, nullable=False)
    # Valor aleatório copiado para a sessão no login. Trocar este valor (sair, trocar a senha)
    # invalida na hora todas as sessões abertas do operador, inclusive um cookie copiado.
    sessao_versao = Column(String, nullable=False)
