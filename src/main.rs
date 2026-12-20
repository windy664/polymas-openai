//! 独立二进制入口（`polymas`）：只做 argv 转发。
//!
//! 装配与监听住在 `polymas::serve::main`，宿主薄壳（Ru41 的 `ru41-gateway`）
//! 调的是同一个函数 ⇒ 独立运行与复用运行不会各走一条实现。

fn main() {
    std::process::exit(polymas::serve::main(std::env::args().collect()));
}
