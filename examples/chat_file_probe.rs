//! 一次性探针：chatim 图片槽位**形状**实验（会打真上游）。
//!
//! 用法：`cargo run --release --example chat_file_probe -- <courseId> <fileId> <shape>`
//! shape = fileIds | files | both | configMsg | all
//!
//! 只打印答复前缀（不落盘）。目的是回答一件事：
//! 「上游到底认哪种 fileId 形状」——猜字段名之前先用真实响应把它钉死。
use polymas::config::ProcessEnv;
use polymas::gateway::net_http::HttpNet;
use polymas::gateway::upstreamclient::UpstreamClient;
use polymas::protocol::pyjson::{PyDict, PyVal, py_str};
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::creds::load_cookie_file;
use polymas::upstream::refresh::apply_cookies;

fn main() {
    let mut cfg = UpstreamConfig::from_env(&ProcessEnv).expect("cfg");
    if (cfg.cookie.is_empty() || cfg.token.is_empty())
        && let Ok(m) = load_cookie_file(&cfg.cookie_file)
    {
        apply_cookies(&mut cfg, &m, &mut None);
    }
    let cid = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "2116067647779602432".to_owned());
    let file_id = std::env::args().nth(2).unwrap_or_default();
    let shape = std::env::args()
        .nth(3)
        .unwrap_or_else(|| "fileIds".to_owned());
    let question = std::env::args()
        .nth(4)
        .unwrap_or_else(|| "这张图是什么颜色？只回答颜色名。".to_owned());
    let user_nid = cfg.user_nid.clone();
    let cookie = cfg.cookie.clone();
    let token = cfg.token.clone();
    let mut up = UpstreamClient::new(cfg, Box::new(HttpNet::new().expect("client")), None);
    let target = up.agent_of_course(&cid).expect("agent");
    let PyVal::Dict(td) = &target else {
        panic!("target 不是 dict")
    };
    let app_code = py_str(td.get("appCode").unwrap_or(&PyVal::None));
    let model = "deepseek-v4.1-flash".to_owned();
    println!("app_code={app_code} default_model={model:?} shape={shape}");

    // 干净会话：上游按 (账号,课程) 维持默认会话 ⇒ 不给游标会串上旧任务
    let clean = std::env::args().nth(5).unwrap_or_default();
    let mut body = build_body(&app_code, &user_nid, &question, &model, &[], &clean);
    apply_shape(&mut body, &file_id, &shape);
    // 原始 POST：打印状态码与正文前缀（诊断用；凭据只在本进程内）
    let json = polymas::protocol::pyjson::py_dumps(&PyVal::Dict(body.clone())).unwrap();
    println!("body_len={}", json.len());
    let client = reqwest::blocking::Client::builder()
        .timeout(std::time::Duration::from_secs(300))
        .build()
        .expect("client");
    let resp = client
        .post("https://cloudapi.polymas.com/chatim/v1/robot/chat")
        .header("Cookie", cookie)
        .header("Authorization", token)
        .header("Content-Type", "application/json")
        .header("Accept", "text/event-stream")
        .body(json)
        .send();
    match resp {
        Ok(r) => {
            let st = r.status();
            let txt = r.text().unwrap_or_default();
            println!("status={st} len={}", txt.len());
            let _ = std::fs::write("/tmp/opencode/probe_raw.txt", &txt);
            let tail: String = txt
                .chars()
                .rev()
                .take(900)
                .collect::<Vec<_>>()
                .into_iter()
                .rev()
                .collect();
            println!("   tail={:?}", tail);
        }
        Err(e) => println!("ERR {e}"),
    }
}

fn build_body(
    app_code: &str,
    user_nid: &str,
    question: &str,
    model: &str,
    file_ids: &[String],
    clean_time: &str,
) -> PyDict {
    use polymas::upstream::body::{ChatBodyInput, build_chat_body};
    struct E;
    impl polymas::config::Env for E {
        fn get(&self, _k: &str) -> Option<String> {
            None
        }
    }
    build_chat_body(
        &ChatBodyInput {
            app_code: app_code.to_owned(),
            question: question.to_owned(),
            model: if model.is_empty() {
                "deepseek-v4.1-flash".to_owned()
            } else {
                model.to_owned()
            },
            user_nid: user_nid.to_owned(),
            clean_time: Some(clean_time.to_owned()),
            now: 1797320000,
            rand: "1234567890".to_owned(),
            file_ids: file_ids.to_vec(),
        },
        &E,
    )
    .body
}

fn apply_shape(body: &mut PyDict, file_id: &str, shape: &str) {
    let Some(PyVal::Dict(meta)) = body.get("metadata") else {
        panic!("metadata 不是 dict")
    };
    let mut meta = meta.clone();
    if let Some(PyVal::Dict(inner)) = meta.get("metadata") {
        let mut inner = inner.clone();
        if shape == "fileIds" || shape == "both" || shape == "all" {
            inner.set("fileIds", PyVal::List(vec![PyVal::Str(file_id.to_owned())]));
        }
        if shape == "files" || shape == "both" || shape == "all" {
            let mut f = PyDict::new();
            f.set("fileId", PyVal::Str(file_id.to_owned()));
            f.set("type", PyVal::Str("image".to_owned()));
            inner.set("files", PyVal::List(vec![PyVal::Dict(f)]));
        }
        meta.set("metadata", PyVal::Dict(inner));
    }
    let want_cm = shape == "configMsg" || shape == "all";
    if want_cm && let Some(PyVal::Dict(cm)) = meta.get("configMsg") {
        let mut cm = cm.clone();
        cm.set("fileIds", PyVal::List(vec![PyVal::Str(file_id.to_owned())]));
        meta.set("configMsg", PyVal::Dict(cm));
    }
    body.set("metadata", PyVal::Dict(meta));
}
