.PHONY: install lint format test db-up db-down db-migrate schedule-install schedule-uninstall

install:
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .

test:
	uv run pytest

db-up:
	docker compose up -d --wait

db-down:
	docker compose down

db-migrate:
	uv run alembic upgrade head

# Daily run at 8:00 with launchd (macOS only). See "Daily run" in README.md.
SCHEDULE_LABEL := com.talent-radar.daily
SCHEDULE_PLIST := $(HOME)/Library/LaunchAgents/$(SCHEDULE_LABEL).plist

schedule-install:
	mkdir -p "$(HOME)/Library/LaunchAgents" "$(HOME)/Library/Logs"
	sed -e 's|__PROJECT_ROOT__|$(CURDIR)|g' -e 's|__HOME__|$(HOME)|g' \
		config/launchd/$(SCHEDULE_LABEL).plist > "$(SCHEDULE_PLIST)"
	plutil -lint "$(SCHEDULE_PLIST)"
	launchctl bootout gui/$$(id -u)/$(SCHEDULE_LABEL) 2>/dev/null || true
	launchctl bootstrap gui/$$(id -u) "$(SCHEDULE_PLIST)"

schedule-uninstall:
	launchctl bootout gui/$$(id -u)/$(SCHEDULE_LABEL) 2>/dev/null || true
	rm -f "$(SCHEDULE_PLIST)"
