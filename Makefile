.PHONY: help test dry-run clean

.DEFAULT: help

# The mint-token profile dry-run reads the dataset as.
PROFILE ?= pennsieve_dev_test_workspace

help:
	@echo "make test     - run the unit tests (no network, nothing to install)"
	@echo "make dry-run  - plan sample-input's manifest against a real dataset, changing nothing:"
	@echo "                DATASET_ID=N:dataset:... [DATASET_FOLDER=...] [PROFILE=...] make dry-run"
	@echo "make clean    - remove data/output/"

test:
	python3 -m unittest discover -s tests -v

# Reads the dataset as you (a token from mint-token) and reports what the
# manifest would do. DRY_RUN=true is set in dev.env.
dry-run: clean
	@test -n "$(DATASET_ID)" || (echo "set DATASET_ID" && exit 2)
	SESSION_TOKEN=$$(mint-token --profile $(PROFILE)) DATASET_ID=$(DATASET_ID) DATASET_FOLDER=$(DATASET_FOLDER) \
		docker compose run --rm --build processor
	@cat data/output/report/report.json

clean:
	rm -rf data/output
