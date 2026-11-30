# `make build` 必须产出 ./target/release/bolt
# 你可以改这个文件，但产物的路径不能变。
BIN := target/release/bolt

build:
	@mkdir -p $(dir $(BIN))
	@if [ -f src/Cargo.toml ]; then \
		cd src && cargo build --release && cp target/release/bolt ../$(BIN); \
	elif [ -f src/go.mod ]; then \
		cd src && go build -o ../$(BIN) ./...; \
	elif [ -f src/Package.swift ]; then \
		cd src && swift build -c release && cp .build/release/bolt ../$(BIN); \
	elif [ -f src/Makefile ]; then \
		$(MAKE) -C src && cp src/build/bolt $(BIN); \
	else \
		echo "src/ 里没有识别到项目，请改 Makefile"; exit 1; \
	fi

clean:
	rm -rf target src/target src/.build
