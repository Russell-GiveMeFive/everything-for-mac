# src/

把实现放在这里。`make build` 需要产出 `../target/release/bolt`。

推荐布局：
- Rust：`src/Cargo.toml` + `src/src/main.rs`
- Go：`src/go.mod` + `src/*.go`
- Swift：`src/Package.swift` + `src/Sources/bolt/main.swift`

参考 `../baseline/bolt` 看命令行的准确形态（它是故意写慢的版本）。
