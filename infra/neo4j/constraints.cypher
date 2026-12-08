// CampusRide — constraints e índices do Neo4j (idempotentes).
// Aplicados por `python -m app.bootstrap`. Uma instrução por linha terminada em ';'.
CREATE CONSTRAINT estudante_id IF NOT EXISTS FOR (e:Estudante) REQUIRE e.id IS UNIQUE;
CREATE CONSTRAINT local_id IF NOT EXISTS FOR (l:Local) REQUIRE l.id IS UNIQUE;
CREATE CONSTRAINT trajeto_id IF NOT EXISTS FOR (t:Trajeto) REQUIRE t.id IS UNIQUE;
CREATE CONSTRAINT corrida_id IF NOT EXISTS FOR (c:Corrida) REQUIRE c.id IS UNIQUE;
CREATE CONSTRAINT preferencia_id IF NOT EXISTS FOR (p:Preferencia) REQUIRE p.id IS UNIQUE;
CREATE INDEX corrida_status IF NOT EXISTS FOR (c:Corrida) ON (c.status);
