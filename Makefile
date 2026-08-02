# raw2jpeg — turn camera RAW files into shareable JPEGs.
#
# The tool runs with no dependencies at all on the `sips` backend: Python 3
# from the system and /usr/bin/sips, both shipped with macOS. `make deps` and
# `make build` are only needed for the optional GPU backend, which is ~4x
# faster but requires compiling a small Swift helper.

SWIFT_SRC := tools/raw2jpeg-gpu.swift
GPU_BIN   := bin/raw2jpeg-gpu
PYTHON    := python3
GUI_PYTHON ?= python3

SRC_DIR   ?= originals
OUT_DIR   ?= out
QUALITY   ?= 85

APP       := build/raw2jpeg.app
ICONSET   := build/icon.iconset

.DEFAULT_GOAL := help

.PHONY: icon
icon: ## Generate icon.icns from icon.png
	@rm -rf $(ICONSET) && mkdir -p $(ICONSET)
	@for s in 16 32 128 256 512; do \
		sips -z $$s $$s icon.png --out $(ICONSET)/icon_$${s}x$${s}.png >/dev/null; \
		sips -z $$((s*2)) $$((s*2)) icon.png \
			--out $(ICONSET)/icon_$${s}x$${s}@2x.png >/dev/null; \
	done
	@iconutil -c icns $(ICONSET) -o build/icon.icns
	@echo "Built build/icon.icns"

.PHONY: app
app: icon ## Assemble raw2jpeg.app (unsigned; built locally so it is not quarantined)
	@rm -rf $(APP)
	@mkdir -p $(APP)/Contents/MacOS $(APP)/Contents/Resources
	@cp packaging/Info.plist $(APP)/Contents/Info.plist
	@cp build/icon.icns $(APP)/Contents/Resources/icon.icns
	@sed -e 's|@PYTHON@|$(GUI_PYTHON)|g' \
		-e 's|@GPU_HELPER@|$(abspath $(GPU_BIN))|g' \
		packaging/launcher.sh > $(APP)/Contents/MacOS/raw2jpeg
	@chmod +x $(APP)/Contents/MacOS/raw2jpeg
	@echo "Built $(APP)"

.PHONY: help
help: ## Show available targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk -F':.*?## ' '{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'
	@echo ""
	@echo "  Variables: SRC_DIR=$(SRC_DIR) OUT_DIR=$(OUT_DIR) QUALITY=$(QUALITY)"

.PHONY: deps
deps: ## Check the toolchain needed for the optional GPU backend
	@echo "Checking dependencies..."
	@printf "  python3   "
	@command -v $(PYTHON) >/dev/null 2>&1 \
		&& echo "ok  ($$($(PYTHON) --version 2>&1))" \
		|| { echo "MISSING"; exit 1; }
	@printf "  sips      "
	@test -x /usr/bin/sips && echo "ok  (/usr/bin/sips)" || { echo "MISSING"; exit 1; }
	@printf "  swiftc    "
	@command -v swiftc >/dev/null 2>&1 \
		&& echo "ok  ($$(swiftc --version 2>&1 | head -1))" \
		|| echo "missing — optional, install with: xcode-select --install"
	@echo ""
	@echo "python3 and sips are all the sips backend needs; both ship with macOS."
	@echo "swiftc is only required to build the GPU backend."

$(GPU_BIN): $(SWIFT_SRC)
	@command -v swiftc >/dev/null 2>&1 \
		|| { echo "swiftc not found. Install with: xcode-select --install"; exit 1; }
	@mkdir -p bin
	swiftc -O -framework CoreImage -framework ImageIO -framework Metal \
		-o $(GPU_BIN) $(SWIFT_SRC)
	@echo "Built $(GPU_BIN)"

.PHONY: build
build: $(GPU_BIN) ## Compile the GPU backend helper

.PHONY: test
test: ## Run the test suite
	@$(PYTHON) -m unittest discover -s tests -v

.PHONY: gui
gui: ## Run the GUI from source (development; requires uv)
	@command -v uv >/dev/null 2>&1 || { echo "uv not found: https://docs.astral.sh/uv/"; exit 1; }
	@uv run --with PySide6 python -m raw2jpeg.gui

.PHONY: convert
convert: ## Convert SRC_DIR into OUT_DIR (auto-selects the fastest backend)
	@$(PYTHON) -m raw2jpeg $(SRC_DIR) $(OUT_DIR) --quality $(QUALITY)

.PHONY: clean
clean: ## Remove the compiled helper (never touches photos)
	@rm -rf bin
	@echo "Removed bin/. Photos in $(SRC_DIR) and $(OUT_DIR) were not touched."
