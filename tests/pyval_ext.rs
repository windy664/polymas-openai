//! 判据：统一的 PyVal 取值口径（`protocol::pyval_ext`）。
use polymas::protocol::pyjson::py_loads;
use polymas::protocol::pyval_ext::{bool_of, f64_of, hex_of, i64_of, list_of, str_of};

fn v(json: &str) -> polymas::protocol::pyjson::PyVal {
    py_loads(json).unwrap()
}

#[test]
fn reads_by_json_type() {
    let d = v(r#"{"s":"x","i":42,"f":1.9,"b":true,"z":0,"arr":[1,2]}"#);
    assert_eq!(str_of(&d, "s"), "x");
    assert_eq!(str_of(&d, "missing"), "");
    assert_eq!(i64_of(&d, "i"), 42);
    assert_eq!(i64_of(&d, "f"), 1, "浮点要截断，不是取 0");
    assert_eq!(f64_of(&d, "f"), Some(1.9));
    assert_eq!(f64_of(&d, "missing"), None);
    assert!(bool_of(&d, "b"));
    assert!(!bool_of(&d, "z"));
    assert!(!bool_of(&d, "missing"));
    assert_eq!(list_of(&d, "arr").len(), 2);
    assert!(list_of(&d, "s").is_empty(), "不是数组 ⇒ 空切片");
}

#[test]
fn hex_is_lowercase_and_stable() {
    assert_eq!(hex_of(&[0x00, 0x1f, 0xab]), "001fab");
    assert_eq!(hex_of(&[]), "");
}

#[test]
fn string_zero_bool_is_false() {
    // 日志里的开关有时写成字符串 "0"
    let d = v(r#"{"a":"0","b":"1","c":""}"#);
    assert!(!bool_of(&d, "a"));
    assert!(bool_of(&d, "b"));
    assert!(!bool_of(&d, "c"));
}
