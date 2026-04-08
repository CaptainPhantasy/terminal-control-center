.PHONY: install run dev clean help

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-12s %s\n", $$1, $$2}'

install: ## Install Python dependencies
	pip install -r requirements.txt

run: ## Start the server on port 3000
	python server.py

dev: ## Start with auto-reload (development)
	uvicorn server:app --host 0.0.0.0 --port 3000 --reload

clean: ## Remove runtime artifacts
	rm -rf __pycache__ static/*.tmp
