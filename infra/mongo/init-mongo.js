// Executado UMA vez pelo container mongo, na primeira inicialização do volume.
// Cria o usuário de aplicação (privilégio mínimo: readWrite + dbAdmin, só nos bancos do app) no banco principal
// e no banco usado pelos testes de integração. Senhas vêm do .env.
const user = process.env.MONGO_APP_USER;
const pwd = process.env.MONGO_APP_PASSWORD;
const dbName = process.env.MONGO_DB || "campusride";

db.getSiblingDB("admin").createUser({
  user: user,
  pwd: pwd,
  roles: [
    // readWrite: CRUD. dbAdmin: necessário para (re)aplicar o validador $jsonSchema (collMod) e índices.
    { role: "readWrite", db: dbName },
    { role: "dbAdmin", db: dbName },
    { role: "readWrite", db: dbName + "_test" },
    { role: "dbAdmin", db: dbName + "_test" },
  ],
});
print("[init-mongo] usuário de aplicação criado: " + user);
// Coleções, validador $jsonSchema e índices são criados pela aplicação
// (python -m app.bootstrap) de forma idempotente — ver app/repositories/mongo_repo.py.
