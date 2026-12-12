//! 判据：Rust 的 refresh 必须与 **TS 实现**逐条一致（可注入的那部分）。

use polymas::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads};
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::creds::join_cookie_string;
use polymas::upstream::refresh::{
    RefreshDeps, apply_cookies, container_candidates, credentials_valid_body, refresh_flow,
    sidecar_fetch_cmd, sidecar_output_cookies, sidecar_trigger_cmd, trigger_output_ok,
};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/refresh_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_refresh_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn cfg_dump(c: &UpstreamConfig) -> Value {
    serde_json::json!({
        "cookie": c.cookie,
        "token": c.token,
        "zhsuid": c.zhsuid,
        "casToken": c.cas_token,
        "credSource": c.cred_source,
    })
}

#[test]
fn apply_cookies_matches_ts() {
    let t = table();
    for c in t["apply"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        // 用测试固定的 sidecar ssh（credSource 会带它）
        let mut cfg = UpstreamConfig {
            sidecar_ssh: "sidecar@host".to_owned(),
            cookie_file: "/tmp/polymas-fixture/cookies.json".to_owned(),
            ..Default::default()
        };
        // ⚠️ 用 py_loads 读 pyDumps 字符串：经 serde_json 会**丢插入序**（cookie 串按序拼）
        let m = py_loads(c["cookie_json"].as_str().unwrap())
            .unwrap()
            .as_dict()
            .cloned()
            .unwrap();
        let mut written: Option<(String, String)> = None;
        let mut writer =
            |path: &str, json: &str| written = Some((path.to_owned(), json.to_owned()));
        apply_cookies(&mut cfg, &m, &mut Some(&mut writer));
        let want: Value = serde_json::from_str(c["expect"].as_str().unwrap()).unwrap();
        assert_eq!(cfg_dump(&cfg), want, "{id}：cfg 不一致");
        let (path, json) = written.expect("应当落盘一次");
        assert_eq!(path, "/tmp/polymas-fixture/cookies.json");
        // 落盘内容 = py_dumps(cookie dict)
        assert_eq!(
            json,
            py_dumps(&PyVal::Dict(m.clone())).unwrap(),
            "{id}：落盘内容"
        );
        // cookie 串 = join_cookie_string
        assert_eq!(cfg.cookie, join_cookie_string(&m), "{id}：cookie 串");
    }
}

#[test]
fn credentials_valid_matches_ts() {
    let t = table();
    for c in t["valid"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let body = c["body"].as_str().unwrap().as_bytes();
        assert_eq!(
            credentials_valid_body(body),
            c["ok"].as_bool().unwrap(),
            "{id}"
        );
    }
}

#[test]
fn refresh_flow_matches_ts() {
    let t = table();
    for c in t["refresh"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let plan = &c["plan"];
        let jars: Vec<Option<PyDict>> = plan["jars_json"]
            .as_array()
            .unwrap()
            .iter()
            .map(|j| {
                j.as_str()
                    .map(|s| py_loads(s).unwrap().as_dict().cloned().unwrap())
            })
            .collect();
        let trigger = plan["trigger"].as_bool().unwrap();
        let bodies: Vec<String> = plan["validBodies"]
            .as_array()
            .unwrap()
            .iter()
            .map(|b| b.as_str().unwrap().to_owned())
            .collect();

        let mut cfg = UpstreamConfig {
            sidecar_ssh: "sidecar@host".to_owned(),
            sidecar_container: "ct".to_owned(),
            cookie_file: "/tmp/polymas-fixture/cookies.json".to_owned(),
            ..Default::default()
        };

        let (mut fetches, mut triggers, mut posts) = (0usize, 0usize, 0usize);
        let mut fetch = |_: &str, _: &str| {
            let m = jars[fetches.min(jars.len() - 1)].clone();
            fetches += 1;
            m
        };
        let mut trig = |_: &str, _: &str| {
            triggers += 1;
            trigger
        };
        let mut valid = |_: &UpstreamConfig| {
            let body = bodies[posts.min(bodies.len() - 1)].as_str();
            posts += 1;
            credentials_valid_body(body.as_bytes())
        };
        let mut write = |_: &str, _: &str| {};
        let got = refresh_flow(
            &mut cfg,
            RefreshDeps {
                fetch_sidecar: &mut fetch,
                trigger_refresh: &mut trig,
                valid: &mut valid,
                write_cookie_file: Some(&mut write),
            },
        );
        assert_eq!(got, c["ok"].as_bool().unwrap(), "{id}：返回值");
        assert_eq!(
            fetches as u64,
            c["fetches"].as_u64().unwrap(),
            "{id}：取 jar 次数"
        );
        assert_eq!(
            triggers as u64,
            c["triggers"].as_u64().unwrap(),
            "{id}：触发次数"
        );
        assert_eq!(posts as u64, c["posts"].as_u64().unwrap(), "{id}：验活次数");
    }
}

// ── 命令构造（TS 未导出 ⇒ 用**硬编码 argv** 钉住；期望值逐字抄自 TS 源码）──────

#[test]
fn sidecar_fetch_cmd_is_pinned() {
    let cmd = sidecar_fetch_cmd("sidecar@host", "ct");
    // argv = ssh + 6 个 -o 对 + 目标 + 远端命令 = 9
    assert_eq!(cmd.len(), 9, "argv 长度");
    assert_eq!(cmd[0], "ssh");
    assert_eq!(
        &cmd[1..7],
        &[
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "-o",
            "StrictHostKeyChecking=no"
        ]
    );
    assert_eq!(cmd[7], "sidecar@host");
    assert!(cmd[8].starts_with("docker exec ct python3 -c \""));
    // 嵌进去的 python：读固定路径 + keep 是**排序后**的 JSON 数组 + 只挑要的名字
    assert!(cmd[8].contains("/app/data/cookies.json"));
    // 远端命令本身是 JSON 引号串 ⇒ 里面的引号是转义形态 \"
    // 远端命令是 JSON 引号串 ⇒ 引号带反斜杠；这里先去掉反斜杠再比，断言更好读
    let unescaped: String = cmd[8].chars().filter(|c| *c != '\\').collect();
    assert!(
        unescaped.contains("keep=[\"AI-POLY-UINFO\",\"CASLOGC\",\"ai-poly\",\"aic-zhs-u\",\"hike-polymas-identity\",\"jt-cas\",\"polymas-token\",\"polymas_locale\",\"zhs-jt-cas\"]"),
        "keep 列表：{unescaped}"
    );
    assert!(cmd[8].contains("ensure_ascii=False"));
}

#[test]
fn sidecar_trigger_cmd_is_pinned() {
    let cmd = sidecar_trigger_cmd("sidecar@host", "ct");
    assert_eq!(cmd.len(), 9);
    assert!(cmd[8].starts_with("docker exec ct sh -c \""));
    assert!(cmd[8].contains(
        "cd /app && timeout 200 xvfb-run -a python3 -u /scripts/refresh_polymas_session.py"
    ));
}

#[test]
fn container_candidates_order() {
    assert_eq!(
        container_candidates("ru41-sidecar"),
        vec!["ru41-sidecar".to_owned(), "clever_cannon".to_owned()]
    );
    assert_eq!(
        container_candidates("other"),
        vec![
            "other".to_owned(),
            "ru41-sidecar".to_owned(),
            "clever_cannon".to_owned()
        ]
    );
}

#[test]
fn sidecar_output_parsing() {
    assert!(sidecar_output_cookies("  ").is_none(), "空输出");
    assert!(sidecar_output_cookies("[1,2]").is_none(), "非 dict");
    assert!(
        sidecar_output_cookies("{\"x\":\"1\"}").is_none(),
        "没有 ai-poly"
    );
    let m = sidecar_output_cookies("  {\"ai-poly\": \"tok\"}  \n").expect("应解析成功");
    assert_eq!(m.get("ai-poly").and_then(|v| v.as_str()), Some("tok"));

    assert!(trigger_output_ok("[refresh] 已写回 abc"));
    assert!(!trigger_output_ok("[refresh] 失败"));
}

#[test]
fn table_is_self_consistent() {
    let t = table();
    let m = &t["meta"];
    assert_eq!(
        m["apply"].as_u64().unwrap() as usize,
        t["apply"].as_array().unwrap().len()
    );
    assert_eq!(
        m["valid"].as_u64().unwrap() as usize,
        t["valid"].as_array().unwrap().len()
    );
    assert_eq!(
        m["refresh"].as_u64().unwrap() as usize,
        t["refresh"].as_array().unwrap().len()
    );
}
