# Thin wrappers: pnpm scripts are the single entry point (see package.json).
.PHONY: setup up down bootstrap demo demo-replay bench trap verify kill clean check

setup: ; pnpm run setup
up: ; pnpm run up
down: ; pnpm run down
bootstrap: ; pnpm run bootstrap
demo: ; pnpm run demo
demo-replay: ; pnpm run demo:replay
bench: ; pnpm run bench
trap: ; pnpm run trap
verify: ; pnpm run verify
kill: ; pnpm run kill --level $(or $(LEVEL),stop)
clean: ; pnpm run clean
check: ; pnpm run check
