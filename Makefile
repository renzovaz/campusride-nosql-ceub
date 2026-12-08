# Atalhos do CampusRide. Cada alvo mostra o comando real equivalente.
.PHONY: env up down reset-volumes seed seed-reset posicoes test test-docker demo demo-pausado logs ps

env:            ## cria o .env a partir do exemplo (não sobrescreve)
	test -f .env || cp .env.example .env

up: env         ## sobe os 4 bancos + init (schemas) + API e espera ficarem saudáveis
	docker compose up -d --build --wait

down:           ## para os containers (mantém os volumes/dados)
	docker compose down

reset-volumes:  ## APAGA todos os dados (volumes) dos 4 bancos
	docker compose down -v

seed:           ## popula os 4 bancos (idempotente)
	docker compose exec api python -m scripts.seed

seed-reset:     ## limpa os dados do CampusRide e popula de novo
	docker compose exec api python -m scripts.seed --reset

posicoes:       ## renova a posição GEO dos motoristas (heartbeat expira em 5 min)
	docker compose exec api python -m scripts.seed --posicoes

test:           ## testes (unitários + integração com os bancos reais) a partir do host
	.venv/bin/pytest -v

test-docker:    ## mesmos testes, rodando dentro do container da API
	docker compose exec api pytest -v

demo:           ## roteiro de demonstração completo (passo a passo)
	docker compose exec api python -m scripts.demo

demo-pausado:   ## idem, aguardando ENTER entre os passos
	docker compose exec -it api python -m scripts.demo --pausar

logs:
	docker compose logs -f api

ps:
	docker compose ps -a
