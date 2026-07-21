.PHONY: up down logs test build doctor clean-demo

up:
	@mkdir -p data
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f --tail=200

test:
	docker compose run --rm --no-deps api pytest -q

build:
	docker compose build

doctor:
	@./scripts/doctor.sh

clean-demo:
	@echo "演示数据只能在网页中删除；评测结果不会被 Makefile 自动清空。"
