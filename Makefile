.PHONY: all test build push

all:
	@printf '\033[1;32m%s\033[0m\n' \
		'Nothing to build. Run "make test" or "make build".'

test:
	python -m pytest tests/ -v

REGISTRY  ?= ghcr.io
IMAGE     ?= $(REGISTRY)/fkzys/news_bot
VERSION   ?= $(shell sed -n 's/^pkgver=//p' PKGBUILD)
PLATFORM  ?= linux/amd64
TAG       := $(IMAGE):$(patsubst v%,%,$(VERSION))

build:
	podman build --platform $(PLATFORM) -t $(TAG) -t $(IMAGE):latest .
	@printf '\n:: Built %s\n' "$(TAG)"

push:
	podman push $(TAG)
	podman push $(IMAGE):latest
	@printf ':: Pushed %s\n' "$(TAG)"
