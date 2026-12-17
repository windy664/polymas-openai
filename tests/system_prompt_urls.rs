//! 判据：`POLYMAS_ALLOW_URLS` 只往系统提示词末尾加**一句话**；默认关时逐字节不变。
use polymas::config::Env;
use polymas::upstream::body::{allow_urls, system_prompt};
use polymas::upstream::consts::{SYSTEM_PROMPT, URL_RULE};

struct E(Vec<(&'static str, &'static str)>);

impl Env for E {
    fn get(&self, key: &str) -> Option<String> {
        self.0
            .iter()
            .find(|(k, _)| *k == key)
            .map(|(_, v)| (*v).to_owned())
    }
}

#[test]
fn default_is_byte_identical() {
    assert_eq!(system_prompt(&E(vec![])), SYSTEM_PROMPT);
    for off in ["0", "off", "false", "no", ""] {
        let e = E(vec![("POLYMAS_ALLOW_URLS", off)]);
        assert!(!allow_urls(&e), "{off:?} 应视为关");
        assert_eq!(system_prompt(&e), SYSTEM_PROMPT, "{off:?}");
    }
}

#[test]
fn on_appends_exactly_one_sentence() {
    let e = E(vec![("POLYMAS_ALLOW_URLS", "1")]);
    assert!(allow_urls(&e));
    let got = system_prompt(&e);
    assert_eq!(got, format!("{SYSTEM_PROMPT}{URL_RULE}"));
    assert_eq!(got.len(), SYSTEM_PROMPT.len() + URL_RULE.len());
    assert!(URL_RULE.contains("URL"));
    assert!(URL_RULE.contains("不要编造"), "必须保留反编造约束");
}

#[test]
fn custom_prompt_also_gets_the_rule() {
    let e = E(vec![
        ("POLYMAS_SYSTEM_PROMPT", "custom:自定义提示"),
        ("POLYMAS_ALLOW_URLS", "yes"),
    ]);
    assert_eq!(system_prompt(&e), format!("自定义提示{URL_RULE}"));
}
