//! 判据：`POLYMAS_RELAX_SCOPE` 只加一句「不要用不在课程范围拒绝技术任务」；默认逐字不变。
use polymas::config::Env;
use polymas::upstream::body::{relax_scope, system_prompt};
use polymas::upstream::consts::{SCOPE_RULE, SYSTEM_PROMPT, URL_RULE};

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
fn default_is_unchanged() {
    assert_eq!(system_prompt(&E(vec![])), SYSTEM_PROMPT);
    for off in ["0", "off", "false", "no", ""] {
        assert!(!relax_scope(&E(vec![("POLYMAS_RELAX_SCOPE", off)])));
        assert_eq!(
            system_prompt(&E(vec![("POLYMAS_RELAX_SCOPE", off)])),
            SYSTEM_PROMPT
        );
    }
}

#[test]
fn scope_only_appends_one_sentence() {
    let got = system_prompt(&E(vec![("POLYMAS_RELAX_SCOPE", "1")]));
    assert_eq!(got, format!("{SYSTEM_PROMPT}{SCOPE_RULE}"));
    assert!(SCOPE_RULE.contains("不在本课程范围"));
}

#[test]
fn url_and_scope_compose_in_fixed_order() {
    let got = system_prompt(&E(vec![
        ("POLYMAS_ALLOW_URLS", "1"),
        ("POLYMAS_RELAX_SCOPE", "1"),
    ]));
    assert_eq!(got, format!("{SYSTEM_PROMPT}{URL_RULE}{SCOPE_RULE}"));
}
