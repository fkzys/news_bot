.PHONY: all test

all:
	@printf '\033[1;32m%s\033[0m\n' \
		'Nothing to build. Run "make test".'

test:
	python -m pytest tests/ -v
