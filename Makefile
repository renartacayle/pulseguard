.PHONY: all build-tui test test-py test-go lint web tui doctor install clean

all: build-tui test

build-tui:
	@mkdir -p dist
	cd tui && go build -ldflags "-s -w" -o ../dist/pulseguard-tui .

test: test-py test-go

test-py:
	python3 -m compileall -q pulseguard tests
	python3 -m unittest discover -s tests -v

test-go:
	cd tui && go vet ./... && go test -v -race ./...

lint:
	python3 -m compileall -q pulseguard tests
	cd tui && go vet ./...

web:
	python3 -m pulseguard.cli web

tui: build-tui
	./dist/pulseguard-tui

doctor:
	python3 -m pulseguard.cli doctor

install:
	./install.sh

clean:
	rm -rf dist build *.egg-info pulseguard/__pycache__ tests/__pycache__ .pytest_cache
