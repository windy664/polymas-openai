//! rest —— 联奕 CAS 单点登录的 REST 客户端**逻辑**（不含网络传输）。
//!
//! 链路（与 Ru41 `adapters/cas_login.rs` 一致，逐条实测过）：
//! 1. `GET {cas_base}/kaptcha?uid=<32hex>` 取算术验证码（PNG，data URI）；
//! 2. 本地模板匹配求解（`cas::solve`）+ Ohdave RSA 加密密码（`cas::ohdave_encrypt`）；
//! 3. `POST {cas_base}/v1/tickets` → TGT；
//! 4. `POST {cas_base}/v1/tickets/<TGT>` 换 ST（免验证码）；
//! 5. `GET <service>?ticket=<ST>` 跟随 302 链，服务端在链上种会话 cookie。
//!
//! ## 为什么这层现在**不含 HTTP**
//! 文档 `六·五 定的路线是 reqwest 随波次 3（upstream）一起进；在此之前把
//! 「请求怎么造、响应怎么判」先搬过来，就能**离线验透**（判据不需要网络）。
//! 传输层只要实现 `CasHttp` 就能接上；本文件不持有任何客户端实例。
//!
//! ⚠️ 两条与生产语义强相关的细节，别「优化」掉：
//! - TGT 必须是 `TGT-` 前缀（否则按 `data.code` 判被拒，缺 code 时是 `UNKNOWN`）；
//! - `service` 可能自带 query（智慧树那条就带）⇒ 追加 ticket 必须走 URL 规则。

use base64::Engine as _;

use super::{EXPONENT_HEX, MODULUS_HEX, ohdave_encrypt, solve};
use crate::protocol::pyjson::py_loads;

/// CAS 票据端点
pub const TICKETS_PATH: &str = "/v1/tickets";
/// CAS 图形验证码端点
pub const KAPTCHA_PATH: &str = "/kaptcha";
/// 浏览器 UA（校园中间件对非浏览器 UA 敏感；传输层使用）
pub const BROWSER_UA: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CasError {
    /// CAS 明确拒绝（带错误码：CODEFALSE / FALSE / NOUSER / USERLOCK …）
    Rejected(String),
    /// 响应不是预期形状（JSON 坏 / 缺字段 / 换 ST 返回怪东西）
    BadResponse(String),
    /// 验证码识别连续失败（模板库该更新了）
    CaptchaUnsolved,
    /// 缺账号或密码
    MissingCredentials,
}

impl std::fmt::Display for CasError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Rejected(code) => write!(f, "CAS 登录被拒绝（{code}）"),
            Self::BadResponse(m) => write!(f, "CAS 响应异常：{m}"),
            Self::CaptchaUnsolved => write!(f, "验证码识别连续失败，请检查模板库"),
            Self::MissingCredentials => write!(f, "缺统一身份认证账号或密码"),
        }
    }
}

impl std::error::Error for CasError {}

/// 截断长串（日志/错误信息里只留可读部分，按**码点**）
pub fn truncate(text: &str, max: usize) -> String {
    if text.chars().count() <= max {
        return text.to_owned();
    }
    text.chars().take(max).collect::<String>() + "…"
}

/// 验证码 uid：CAS 接受客户端任意字符串，本项目用 32 位 hex。
/// ⚠️ 随机源由调用方给（测试要可复现），不在这里读 OS 随机数。
pub fn uid_from_hex(hex: &str) -> String {
    hex.to_owned()
}

/// `GET {cas_base}/kaptcha?uid=<uid>`
pub fn captcha_url(cas_base: &str, uid: &str) -> String {
    format!(
        "{}{}?uid={}",
        cas_base.trim_end_matches('/'),
        KAPTCHA_PATH,
        uid
    )
}

/// `POST {cas_base}/v1/tickets`
pub fn tickets_url(cas_base: &str) -> String {
    format!("{}{}", cas_base.trim_end_matches('/'), TICKETS_PATH)
}

/// `POST {cas_base}/v1/tickets/<TGT>`（TGT 自带前缀，容忍前导斜杠）
pub fn ticket_url(cas_base: &str, tgt: &str) -> String {
    format!(
        "{}{}/{}",
        cas_base.trim_end_matches('/'),
        TICKETS_PATH,
        tgt.trim_start_matches('/')
    )
}

/// `GET <service>?ticket=<ST>`：service 自带 query 时按 URL 规则追加
pub fn apply_url(service: &str, st: &str) -> Result<String, CasError> {
    if st.starts_with("http") {
        return Ok(st.to_owned());
    }
    let mut url = url::Url::parse(service)
        .map_err(|e| CasError::BadResponse(format!("service 不是合法 URL（{e}）：{service}")))?;
    url.query_pairs_mut().append_pair("ticket", st);
    Ok(url.to_string())
}

/// CAS 登录表单（字段顺序与 Ru41/抓包一致；`loginType` 是空串但**必须出现**）
pub fn login_form<'a>(
    username: &'a str,
    password: &'a str,
    service: &'a str,
    captcha_uid: &'a str,
    captcha_code: &'a str,
) -> Vec<(&'a str, String)> {
    let encrypted = ohdave_encrypt(password, EXPONENT_HEX, MODULUS_HEX);
    vec![
        ("username", username.to_owned()),
        ("password", encrypted),
        ("service", service.to_owned()),
        ("loginType", String::new()),
        ("id", captcha_uid.to_owned()),
        ("code", captcha_code.to_owned()),
    ]
}

/// 换 ST 表单
pub fn service_ticket_form(service: &str) -> Vec<(&str, &str)> {
    vec![("service", service), ("loginToken", "loginToken")]
}

/// 验证码响应：`{"uid": "...", "content": "data:image/png;base64,..."}`
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Kaptcha {
    pub uid: Option<String>,
    pub png: Vec<u8>,
}

/// 解析 `/kaptcha` 响应（content 可带 data URI 前缀，也可只给 base64）
pub fn parse_kaptcha(json: &str) -> Result<Kaptcha, CasError> {
    // ⚠️ 用项目自己的 py_loads（协议层同款）而不是 serde_json：CAS 响应是标准 JSON，
    //    正好是「已经合法时的快路径」，也免得为两个字段引入运行时 serde 依赖。
    let v = py_loads(json)
        .map_err(|e| CasError::BadResponse(format!("验证码响应不是合法 JSON（{e}）")))?;
    let dict = v
        .as_dict()
        .ok_or_else(|| CasError::BadResponse("验证码响应不是 JSON 对象".into()))?;
    let content = dict
        .get("content")
        .and_then(|c| c.as_str())
        .ok_or_else(|| CasError::BadResponse("验证码响应缺少 content".into()))?;
    let b64 = content
        .split_once(',')
        .map(|(_, tail)| tail)
        .unwrap_or(content);
    let png = base64::engine::general_purpose::STANDARD
        .decode(b64)
        .map_err(|e| CasError::BadResponse(format!("验证码 base64 解码失败（{e}）")))?;
    if png.is_empty() {
        return Err(CasError::BadResponse("验证码图片为空".into()));
    }
    Ok(Kaptcha {
        uid: dict
            .get("uid")
            .and_then(|u| u.as_str())
            .filter(|u| !u.is_empty())
            .map(|u| u.to_owned()),
        png,
    })
}

/// 解析 `/v1/tickets` 登录响应：`{"tgt": "TGT-…"}` 或 `{"data": {"code": "CODEFALSE"}}`
pub fn parse_tickets_response(json: &str) -> Result<String, CasError> {
    let v = py_loads(json)
        .map_err(|e| CasError::BadResponse(format!("登录响应不是合法 JSON（{e}）")))?;
    let dict = v
        .as_dict()
        .ok_or_else(|| CasError::BadResponse("登录响应不是 JSON 对象".into()))?;
    if let Some(tgt) = dict.get("tgt").and_then(|t| t.as_str())
        && tgt.starts_with("TGT-")
    {
        return Ok(tgt.to_owned());
    }
    let code = dict
        .get("data")
        .and_then(|d| d.as_dict())
        .and_then(|d| d.get("code"))
        .and_then(|c| c.as_str())
        .unwrap_or("UNKNOWN");
    Err(CasError::Rejected(code.to_owned()))
}

/// 校验换 ST 的响应文本（正常是 `ST-…`；个别链路直接给回跳 URL）
pub fn parse_service_ticket(text: &str) -> Result<String, CasError> {
    let st = text.trim().to_owned();
    if st.starts_with("ST-") || st.starts_with("http") {
        return Ok(st);
    }
    Err(CasError::BadResponse(format!(
        "换 ST 响应异常：{}",
        truncate(&st, 80)
    )))
}

// ── 自动登录循环（取图 → 求解 → 提交；CODEFALSE 换图重试）──────────────────

/// 传输层要实现的三个动作。波次 3 用 reqwest 实现；测试用桩。
pub trait CasTransport {
    /// 取验证码原始 JSON（`/kaptcha` 响应体）
    fn fetch_kaptcha(&mut self, url: &str) -> Result<String, CasError>;
    /// POST 登录表单，返回响应 JSON；返回被拒码
    fn post_login(&mut self, url: &str, form: &[(&str, String)]) -> Result<String, CasError>;
}

/// 自动登录：识别失败换图重试；`CODEFALSE` 也换图重试；硬失败（FALSE/NOUSER/USERLOCK…）立即返回，
/// ⚠️ **不重试硬失败**（连续撞限流会把账号锁住）。
pub fn auto_login<T: CasTransport>(
    transport: &mut T,
    cas_base: &str,
    username: &str,
    password: &str,
    service: &str,
    uid_seed: &[&str],
    attempts: usize,
) -> Result<String, CasError> {
    if username.is_empty() || password.is_empty() {
        return Err(CasError::MissingCredentials);
    }
    let mut last_err: Option<CasError> = None;
    for i in 0..attempts {
        let uid = uid_seed
            .get(i)
            .map(|s| uid_from_hex(s))
            .unwrap_or_else(|| format!("{:032x}", i + 1));
        let json = transport.fetch_kaptcha(&captcha_url(cas_base, &uid))?;
        let kaptcha = parse_kaptcha(&json)?;
        let uid = kaptcha.uid.unwrap_or(uid);
        let Some(answer) = solve(&kaptcha.png) else {
            last_err = Some(CasError::CaptchaUnsolved);
            continue;
        };
        let form = login_form(username, password, service, &uid, &answer);
        let body = transport.post_login(&tickets_url(cas_base), &form)?;
        match parse_tickets_response(&body) {
            Ok(tgt) => return Ok(tgt),
            Err(CasError::Rejected(code)) if code == "CODEFALSE" => {
                last_err = Some(CasError::Rejected(code));
            }
            Err(e) => return Err(e),
        }
    }
    Err(last_err.unwrap_or(CasError::CaptchaUnsolved))
}

/// 换 ST 之后要请求的受理 URL（跟随 302 链由传输层做）。
pub fn ticket_apply_url(service: &str, st_body: &str) -> Result<String, CasError> {
    let st = parse_service_ticket(st_body)?;
    apply_url(service, &st)
}

#[cfg(test)]
mod tests {
    use super::*;

    // ── URL 构造 ────────────────────────────────────────────────────────

    #[test]
    fn urls_match_documented_shapes() {
        assert_eq!(
            captcha_url("https://cas.example/lyuapServer", "abc123"),
            "https://cas.example/lyuapServer/kaptcha?uid=abc123"
        );
        // 基址带尾斜杠不许出现双斜杠
        assert_eq!(
            captcha_url("https://cas.example/lyuapServer/", "abc123"),
            "https://cas.example/lyuapServer/kaptcha?uid=abc123"
        );
        assert_eq!(
            tickets_url("https://cas.example/lyuapServer"),
            "https://cas.example/lyuapServer/v1/tickets"
        );
        assert_eq!(
            ticket_url("https://cas.example/lyuapServer", "/TGT-9"),
            "https://cas.example/lyuapServer/v1/tickets/TGT-9"
        );
        assert_eq!(
            ticket_url("https://cas.example/lyuapServer", "TGT-9"),
            "https://cas.example/lyuapServer/v1/tickets/TGT-9"
        );
    }

    /// ⭐ service 可能自带 query（智慧树那条就带）⇒ 必须按 URL 规则追加，不许硬拼 "?ticket="
    #[test]
    fn apply_url_respects_existing_query() {
        assert_eq!(
            apply_url("https://jwxt.example/sso/lyiotlogin", "ST-1").unwrap(),
            "https://jwxt.example/sso/lyiotlogin?ticket=ST-1"
        );
        assert_eq!(
            apply_url("https://gw.example/v1/login/gologin?x=1", "ST-1").unwrap(),
            "https://gw.example/v1/login/gologin?x=1&ticket=ST-1"
        );
        // ST 本身是回跳 URL 时原样返回（个别链路这么给）
        assert_eq!(
            apply_url("https://jwxt.example/sso", "https://x.example/?ticket=ST-2").unwrap(),
            "https://x.example/?ticket=ST-2"
        );
        assert!(matches!(
            apply_url("not a url", "ST-1"),
            Err(CasError::BadResponse(_))
        ));
    }

    // ── 登录表单 ────────────────────────────────────────────────────────

    /// 表单字段顺序与抓包一致；密码必须是 Ohdave 密文（与前端向量逐字相同）
    #[test]
    fn login_form_encrypts_password_and_keeps_field_order() {
        let form = login_form("user1", "abc123", "https://svc/x", "uid-1", "10");
        let keys: Vec<&str> = form.iter().map(|(k, _)| *k).collect();
        assert_eq!(
            keys,
            vec!["username", "password", "service", "loginType", "id", "code"]
        );
        assert_eq!(form[0].1, "user1");
        assert_eq!(form[2].1, "https://svc/x");
        assert_eq!(form[3].1, "", "loginType 是空串但必须出现");
        assert_eq!(form[4].1, "uid-1");
        assert_eq!(form[5].1, "10");
        // 前端向量（cas_vectors.json 的 frontend-abc123）——期望值独立于本实现
        assert_eq!(
            form[1].1,
            "754a54d655d2c24a649ee9cba2e62348dffde8493adcfe7b78a9b3d499c7579b74013e5eda83b580f99a6060583ae9d57fba94b8a90496338a4fb3becb289194844d892f3e8af62f83f3e195ffe7b134b3dbc4a2c87cfe3f41b3e6436c1fdc76b696ddcd8bc1e5c5007784dbb87864bb0292859a5977997c470720b523387728"
        );
    }

    #[test]
    fn service_ticket_form_has_login_token() {
        let form = service_ticket_form("https://svc/x");
        assert_eq!(
            form,
            vec![("service", "https://svc/x"), ("loginToken", "loginToken")]
        );
    }

    // ── 响应解析 ────────────────────────────────────────────────────────

    fn b64(bytes: &[u8]) -> String {
        base64::engine::general_purpose::STANDARD.encode(bytes)
    }

    #[test]
    fn kaptcha_accepts_data_uri_and_bare_base64() {
        let png = vec![0x89u8, b'P', b'N', b'G', 1, 2, 3];
        let with_uri = format!(
            "{{\"uid\": \"u1\", \"content\": \"data:image/png;base64,{}\"}}",
            b64(&png)
        );
        let k = parse_kaptcha(&with_uri).unwrap();
        assert_eq!(k.uid.as_deref(), Some("u1"));
        assert_eq!(k.png, png);

        let bare = format!("{{\"content\": \"{}\"}}", b64(&png));
        let k2 = parse_kaptcha(&bare).unwrap();
        assert_eq!(k2.uid, None, "缺 uid ⇒ None（调用方用自己的 uid）");
        assert_eq!(k2.png, png);
    }

    #[test]
    fn kaptcha_rejects_bad_shapes() {
        assert!(matches!(
            parse_kaptcha("not json"),
            Err(CasError::BadResponse(_))
        ));
        assert!(matches!(
            parse_kaptcha("{\"uid\": \"u\"}"),
            Err(CasError::BadResponse(_))
        ));
        assert!(matches!(
            parse_kaptcha("{\"content\": \"!!!\"}"),
            Err(CasError::BadResponse(_))
        ));
        // 空图片：base64("") 解码成功但长度 0 ⇒ 明确失败（不许当「识别不出来」混过去）
        assert!(matches!(
            parse_kaptcha("{\"content\": \"\"}"),
            Err(CasError::BadResponse(_))
        ));
    }

    #[test]
    fn tickets_response_requires_tgt_prefix() {
        assert_eq!(
            parse_tickets_response("{\"tgt\": \"TGT-123\"}").unwrap(),
            "TGT-123"
        );
        // 没有 TGT- 前缀 ⇒ 按被拒处理（缺 code 时是 UNKNOWN）
        assert_eq!(
            parse_tickets_response("{\"tgt\": \"NOPE\"}"),
            Err(CasError::Rejected("UNKNOWN".into()))
        );
        assert_eq!(
            parse_tickets_response("{\"data\": {\"code\": \"CODEFALSE\"}}"),
            Err(CasError::Rejected("CODEFALSE".into()))
        );
        assert!(matches!(
            parse_tickets_response("oops"),
            Err(CasError::BadResponse(_))
        ));
    }

    #[test]
    fn service_ticket_accepts_st_and_url() {
        assert_eq!(parse_service_ticket(" ST-abc \n").unwrap(), "ST-abc");
        assert_eq!(
            parse_service_ticket("https://x.example/?ticket=ST-1").unwrap(),
            "https://x.example/?ticket=ST-1"
        );
        assert!(matches!(
            parse_service_ticket("garbage"),
            Err(CasError::BadResponse(_))
        ));
    }

    #[test]
    fn truncate_counts_code_points() {
        assert_eq!(truncate("智慧树单点登录", 3), "智慧树…");
        assert_eq!(truncate("abc", 10), "abc");
    }

    // ── 自动登录循环 ────────────────────────────────────────────────────

    /// 桩：按队列返回响应；记录调用次数
    struct Stub {
        kaptchas: Vec<String>,
        logins: Vec<String>,
        fetched: usize,
        posted: usize,
        last_form: Option<Vec<(String, String)>>,
    }

    impl Stub {
        fn new(kaptchas: Vec<&str>, logins: Vec<&str>) -> Self {
            Self {
                kaptchas: kaptchas.into_iter().map(str::to_owned).collect(),
                logins: logins.into_iter().map(str::to_owned).collect(),
                fetched: 0,
                posted: 0,
                last_form: None,
            }
        }
    }

    impl CasTransport for Stub {
        fn fetch_kaptcha(&mut self, _url: &str) -> Result<String, CasError> {
            let out = self
                .kaptchas
                .get(self.fetched)
                .cloned()
                .unwrap_or_else(|| self.kaptchas.last().cloned().unwrap_or_default());
            self.fetched += 1;
            Ok(out)
        }

        fn post_login(&mut self, _url: &str, form: &[(&str, String)]) -> Result<String, CasError> {
            let out = self
                .logins
                .get(self.posted)
                .cloned()
                .unwrap_or_else(|| self.logins.last().cloned().unwrap_or_default());
            self.posted += 1;
            self.last_form = Some(
                form.iter()
                    .map(|(k, v)| ((*k).to_owned(), v.clone()))
                    .collect(),
            );
            Ok(out)
        }
    }

    fn captcha_json_for(path: &str) -> String {
        let png = std::fs::read(path).expect("读不到 fixture");
        format!(
            "{{\"uid\": \"uid-fixed\", \"content\": \"data:image/png;base64,{}\"}}",
            b64(&png)
        )
    }

    const TGT_OK: &str = r#"{"tgt": "TGT-9"}"#;
    const CODE_FALSE: &str = r#"{"data": {"code": "CODEFALSE"}}"#;
    const LOGIN_FALSE: &str = r#"{"data": {"code": "FALSE"}}"#;

    /// ① 识别不出来 ⇒ 换图重试；② CODEFALSE ⇒ 换图重试；③ 成功即返回
    #[test]
    fn auto_login_retries_bad_captcha_and_codefalse() {
        let good = captcha_json_for("tests/fixtures/cas_captcha/00.png");
        let mut stub = Stub::new(
            vec!["{\"content\": \"bm90IGEgcG5n\"}", &good, &good],
            vec![CODE_FALSE, TGT_OK],
        );
        let tgt = auto_login(
            &mut stub,
            "https://cas.example/lyuapServer",
            "user1",
            "abc123",
            "https://svc/x",
            &["seed1", "seed2", "seed3"],
            5,
        )
        .expect("应当登录成功");
        assert_eq!(tgt, "TGT-9");
        assert_eq!(stub.fetched, 3, "第一次图坏、第二次 CODEFALSE，共取三次图");
        assert_eq!(stub.posted, 2, "坏图那次不提交；提交两次");
        let form = stub.last_form.unwrap();
        assert_eq!(form[0].1, "user1");
        assert_eq!(form[5].1, "10", "fixture 00 的算式是 8+2");
    }

    /// 硬失败（密码错 / 账号锁）**不许重试**（连续撞限流会锁号）
    #[test]
    fn auto_login_does_not_retry_hard_failure() {
        let good = captcha_json_for("tests/fixtures/cas_captcha/00.png");
        let mut stub = Stub::new(vec![&good, &good], vec![LOGIN_FALSE, TGT_OK]);
        let err = auto_login(
            &mut stub,
            "https://cas.example/lyuapServer",
            "user1",
            "wrong",
            "https://svc/x",
            &["s1", "s2"],
            5,
        )
        .unwrap_err();
        assert_eq!(err, CasError::Rejected("FALSE".into()));
        assert_eq!(stub.posted, 1, "硬失败只提交一次");
    }

    #[test]
    fn auto_login_rejects_missing_credentials() {
        let mut stub = Stub::new(vec![], vec![]);
        assert_eq!(
            auto_login(&mut stub, "https://cas", "", "p", "https://svc", &["s"], 3),
            Err(CasError::MissingCredentials)
        );
        assert_eq!(stub.fetched, 0);
    }

    /// 全程识别不出来 ⇒ CaptchaUnsolved（而不是静默返回空串）
    #[test]
    fn auto_login_reports_unsolved_captcha() {
        let bad = "{\"content\": \"bm90IGEgcG5n\"}";
        let mut stub = Stub::new(vec![bad, bad], vec![]);
        let err = auto_login(
            &mut stub,
            "https://cas",
            "u",
            "p",
            "https://svc",
            &["s1"],
            2,
        )
        .unwrap_err();
        assert_eq!(err, CasError::CaptchaUnsolved);
        assert_eq!(stub.posted, 0);
    }

    /// 换 ST → 受理 URL（transport 只负责 GET，这里验拼出来的地址）
    #[test]
    fn ticket_apply_url_uses_service_query_rules() {
        assert_eq!(
            ticket_apply_url("https://jwxt.example/sso/lyiotlogin", " ST-7 \n").unwrap(),
            "https://jwxt.example/sso/lyiotlogin?ticket=ST-7"
        );
        assert!(matches!(
            ticket_apply_url("https://jwxt.example/sso", "oops"),
            Err(CasError::BadResponse(_))
        ));
    }
}
