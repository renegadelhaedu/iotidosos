from database.dao import engine, Base, Session, LogDB, PessoaDB, restringir_permissao_do_banco

# Cria só as tabelas que faltam (inclusive a de operadores do login); não altera as que já existem
Base.metadata.create_all(engine)
# Dado de saúde, API keys e chaves dos dispositivos: arquivo legível só pelo dono
restringir_permissao_do_banco()
