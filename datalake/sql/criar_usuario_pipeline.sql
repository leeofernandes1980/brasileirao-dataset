-- Cria o usuário dedicado do pipeline (carga em load_mysql.py), com permissões
-- apenas no banco do Brasileirão. Rode UMA vez, como root, no MySQL Workbench
-- ou: mysql -u root -p < datalake/sql/criar_usuario_pipeline.sql
--
-- ANTES DE RODAR: troque o valor de @senha_pipeline abaixo por uma senha forte
-- (20+ caracteres, só letras e números: o load_mysql.py monta uma URL de conexão
-- e símbolos como @ : / # quebram essa URL). NÃO commite o arquivo com a senha
-- preenchida; o hook do gitleaks bloqueia, mas o certo é nem chegar lá.
-- Depois coloque a mesma senha em datalake/.env (MYSQL_USER / MYSQL_PASSWORD).

SET @senha_pipeline = '<<DEFINA_UMA_SENHA_FORTE_AQUI>>';

-- IF NOT EXISTS + ALTER USER: pode rodar de novo para trocar a senha.
-- QUOTE() escapa a senha com segurança dentro do comando dinâmico.
SET @sql = 'CREATE USER IF NOT EXISTS ''brasileirao_pipeline''@''localhost''';
PREPARE s FROM @sql; EXECUTE s; DEALLOCATE PREPARE s;

SET @sql = CONCAT('ALTER USER ''brasileirao_pipeline''@''localhost'' IDENTIFIED BY ', QUOTE(@senha_pipeline));
PREPARE s FROM @sql; EXECUTE s; DEALLOCATE PREPARE s;

SET @senha_pipeline = NULL;
SET @sql = NULL;

-- Só o necessário para o load_mysql.py: criar o banco se não existir, recriar
-- tabelas (to_sql if_exists=replace), índices e views.
-- Sem GRANT OPTION, sem acesso a outros bancos, sem privilégios globais.
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, DROP, ALTER, INDEX,
      CREATE VIEW, SHOW VIEW
   ON `brasileirao_datalake`.* TO 'brasileirao_pipeline'@'localhost';

FLUSH PRIVILEGES;

-- Conferência (deve listar só o banco brasileirao_datalake):
SHOW GRANTS FOR 'brasileirao_pipeline'@'localhost';
