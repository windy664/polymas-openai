//! 判据：`upload`（**净新增**，TS 无前身）——multipart 形状 / ID 归一 / 客户端边界。
//!
//! ⚠️ 没有 TS 期望表（该模块 TS 侧不存在）：期望值是**独立硬编码**的——
//!    multipart 按 RFC 7578 的字节形状，ID 规则按 docs §7.5.1（fileId → bizId → 报错）。

use std::cell::RefCell;

use polymas::config::MapEnv;
use polymas::protocol::pyjson::{PyNum, PyVal, py_loads};
use polymas::upload::extract_inline_images;
use polymas::upload::{
    DEFAULT_MAX_BYTES, MAX_ATTACHMENTS, MultipartRequest, MultipartResponse, UploadClient,
    UploadError, UploadFile, UploadTransport, build_multipart, fill_file_ids,
    multipart_content_type, normalize_file_id, parse_upload_response,
};
use polymas::upstream::body::{ChatBodyInput, build_chat_body};

fn load(s: &str) -> PyVal {
    py_loads(s).unwrap()
}

#[test]
fn multipart_bytes_are_rfc_shaped() {
    let file = UploadFile {
        name: "a.png".to_owned(),
        mime: "image/png".to_owned(),
        bytes: vec![1, 2, 3],
    };
    let fields = vec![("folderId".to_owned(), "f1".to_owned())];
    let got = build_multipart("B", &fields, &file);
    let want = b"--B\r\nContent-Disposition: form-data; name=\"folderId\"\r\n\r\nf1\r\n--B\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.png\"\r\nContent-Type: image/png\r\n\r\n\x01\x02\x03\r\n--B--\r\n".to_vec();
    assert_eq!(got, want);
    assert_eq!(
        multipart_content_type("B"),
        "multipart/form-data; boundary=B"
    );
    // 空字段列表也可以
    let got2 = build_multipart("X", &[], &file);
    assert!(got2.starts_with(b"--X\r\nContent-Disposition: form-data; name=\"file\""));
    assert!(got2.ends_with(b"\r\n--X--\r\n"));
}

#[test]
fn file_id_normalization() {
    // fileId 优先
    assert_eq!(
        normalize_file_id(&load(r#"{"fileId":"a","bizId":"b"}"#)),
        Some("a".to_owned())
    );
    // fileId 空 ⇒ bizId
    assert_eq!(
        normalize_file_id(&load(r#"{"fileId":"","bizId":"b"}"#)),
        Some("b".to_owned())
    );
    assert_eq!(
        normalize_file_id(&load(r#"{"fileId":null,"bizId":"b"}"#)),
        Some("b".to_owned())
    );
    // 都空 / 非 dict
    assert_eq!(normalize_file_id(&load(r#"{"fileId":""}"#)), None);
    assert_eq!(normalize_file_id(&load("5")), None);

    // fill_file_ids：正常两条
    let files = vec![load(r#"{"fileId":"a"}"#), load(r#"{"bizId":"b"}"#)];
    assert_eq!(
        fill_file_ids(&files).unwrap(),
        vec!["a".to_owned(), "b".to_owned()]
    );
    // 缺 ID ⇒ 报错（不许静默）
    let err = fill_file_ids(&[load(r#"{"fileId":"a"}"#), load("{}")]).unwrap_err();
    assert_eq!(err, UploadError::MissingFileId { index: 1 });
    // 超过 5 个
    let many: Vec<PyVal> = (0..=MAX_ATTACHMENTS)
        .map(|i| load(&format!(r#"{{"fileId":"f{i}"}}"#)))
        .collect();
    assert_eq!(
        fill_file_ids(&many).unwrap_err(),
        UploadError::TooManyAttachments {
            n: 6,
            max: MAX_ATTACHMENTS
        }
    );
}

#[test]
fn response_parsing() {
    let full = parse_upload_response(&load(
        r#"{"fileId":"f1","bizId":"b1","uuid":"u","ossUrl":"http://o","fileName":"a.png","size":123,"suffix":"png"}"#,
    ))
    .unwrap();
    assert_eq!(full.file_id, "f1");
    assert_eq!(full.biz_id.as_deref(), Some("b1"));
    assert_eq!(full.uuid.as_deref(), Some("u"));
    assert_eq!(full.oss_url.as_deref(), Some("http://o"));
    assert_eq!(full.file_name.as_deref(), Some("a.png"));
    assert_eq!(full.suffix.as_deref(), Some("png"));
    assert_eq!(full.size, Some(PyVal::Num(PyNum::new("123"))));

    // fileId 空 ⇒ bizId
    let b = parse_upload_response(&load(r#"{"fileId":"","bizId":"b1"}"#)).unwrap();
    assert_eq!(b.file_id, "b1");
    // size=0 视为缺失（falsy）
    assert_eq!(
        parse_upload_response(&load(r#"{"fileId":"f","size":0}"#))
            .unwrap()
            .size,
        None
    );
    // 都空 ⇒ BadResponse
    assert!(matches!(
        parse_upload_response(&load(r#"{"uuid":"u"}"#)),
        Err(UploadError::BadResponse(_))
    ));
    assert!(matches!(
        parse_upload_response(&load("[1]")),
        Err(UploadError::BadResponse(_))
    ));
}

// ── 传输桩 ────────────────────────────────────────────────────────────

struct StubTransport {
    requests: RefCell<Vec<MultipartRequest>>,
    response: Result<MultipartResponse, UploadError>,
}

impl UploadTransport for StubTransport {
    fn post_multipart(&mut self, req: &MultipartRequest) -> Result<MultipartResponse, UploadError> {
        self.requests.borrow_mut().push(req.clone());
        self.response.clone()
    }
}

fn ok_response(body: &str) -> Result<MultipartResponse, UploadError> {
    Ok(MultipartResponse {
        status: 200,
        body: body.as_bytes().to_vec(),
    })
}

#[test]
fn client_sends_multipart_and_parses() {
    let mut stub = StubTransport {
        requests: RefCell::new(Vec::new()),
        response: ok_response(r#"{"fileId":"f1","fileName":"a.png"}"#),
    };
    let headers = vec![("Cookie".to_owned(), "c=1".to_owned())];
    {
        let mut client = UploadClient {
            base_url: "https://cloudapi.polymas.com".to_owned(),
            boundary: "B".to_owned(),
            timeout: 30,
            max_bytes: DEFAULT_MAX_BYTES,
            folder_id: Some("fid".to_owned()),
            headers: headers.clone(),
            transport: &mut stub,
        };
        let file = UploadFile {
            name: "a.png".to_owned(),
            mime: "image/png".to_owned(),
            bytes: vec![9],
        };
        let r = client
            .upload(&file, &[("k".to_owned(), "v".to_owned())])
            .unwrap();
        assert_eq!(r.file_id, "f1");
        assert_eq!(r.file_name.as_deref(), Some("a.png"));
    }
    let reqs = stub.requests.borrow();
    assert_eq!(reqs.len(), 1);
    let req = &reqs[0];
    assert_eq!(
        req.url,
        "https://cloudapi.polymas.com/basic-resource/file/upload?folderId=fid&hidden=false"
    );
    assert_eq!(req.timeout, 30);
    assert_eq!(req.headers, headers);
    let text = String::from_utf8_lossy(&req.body);
    assert!(text.contains("name=\"k\"\r\n\r\nv\r\n"));
    assert!(text.contains("filename=\"a.png\"\r\nContent-Type: image/png\r\n\r\n"));
    assert!(text.ends_with("\r\n--B--\r\n"));
}

#[test]
fn client_limits_and_errors() {
    // 超体积：不发请求
    let mut stub = StubTransport {
        requests: RefCell::new(Vec::new()),
        response: ok_response(r#"{"fileId":"f1"}"#),
    };
    {
        let mut client = UploadClient {
            base_url: "http://x".to_owned(),
            boundary: "B".to_owned(),
            timeout: 1,
            max_bytes: 2,
            folder_id: None,
            headers: Vec::new(),
            transport: &mut stub,
        };
        let file = UploadFile {
            name: "a".to_owned(),
            mime: "m".to_owned(),
            bytes: vec![1, 2, 3],
        };
        assert_eq!(
            client.upload(&file, &[]).unwrap_err(),
            UploadError::FileTooLarge { bytes: 3, max: 2 }
        );
        // 恰好等于上限也允许（bytes == max）
        let exact = UploadFile {
            name: "e".to_owned(),
            mime: "m".to_owned(),
            bytes: vec![1, 2],
        };
        client.upload(&exact, &[]).unwrap();
        // 无 folderId 时 URL 不带 query
        let small = UploadFile {
            name: "a".to_owned(),
            mime: "m".to_owned(),
            bytes: vec![1],
        };
        client.upload(&small, &[]).unwrap();
    }
    assert_eq!(stub.requests.borrow().len(), 2);
    assert_eq!(
        stub.requests.borrow()[0].url,
        "http://x/basic-resource/file/upload"
    );

    // 非 2xx
    let mut bad = StubTransport {
        requests: RefCell::new(Vec::new()),
        response: Ok(MultipartResponse {
            status: 500,
            body: b"{}".to_vec(),
        }),
    };
    let mut client = UploadClient {
        base_url: "http://x".to_owned(),
        boundary: "B".to_owned(),
        timeout: 1,
        max_bytes: 10,
        folder_id: None,
        headers: Vec::new(),
        transport: &mut bad,
    };
    let f = UploadFile {
        name: "a".to_owned(),
        mime: "m".to_owned(),
        bytes: vec![1],
    };
    assert!(matches!(
        client.upload(&f, &[]),
        Err(UploadError::Transport(_))
    ));

    // 3xx 也算失败
    let mut redirect = StubTransport {
        requests: RefCell::new(Vec::new()),
        response: Ok(MultipartResponse {
            status: 302,
            body: b"{}".to_vec(),
        }),
    };
    let mut c3 = UploadClient {
        base_url: "http://x".to_owned(),
        boundary: "B".to_owned(),
        timeout: 1,
        max_bytes: 10,
        folder_id: None,
        headers: Vec::new(),
        transport: &mut redirect,
    };
    assert!(matches!(c3.upload(&f, &[]), Err(UploadError::Transport(_))));

    // 坏 JSON
    let mut badjson = StubTransport {
        requests: RefCell::new(Vec::new()),
        response: ok_response("nope"),
    };
    let mut client = UploadClient {
        base_url: "http://x".to_owned(),
        boundary: "B".to_owned(),
        timeout: 1,
        max_bytes: 10,
        folder_id: None,
        headers: Vec::new(),
        transport: &mut badjson,
    };
    assert!(matches!(
        client.upload(&f, &[]),
        Err(UploadError::BadResponse(_))
    ));
}

#[test]
fn extracts_only_real_image_payloads() {
    let msgs = load(
        r#"[{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
            {"type": "input_image", "image_url": "data:image/jpeg;base64,BB=="},
            {"type": "image", "image": {"base64": "CC"}},
            {"type": "image_url", "image_url": {"url": ""}},
            {"type": "text", "text": "x"}
        ]}]"#,
    );
    assert_eq!(
        extract_inline_images(&msgs),
        vec![
            "data:image/png;base64,AA==".to_owned(),
            "data:image/jpeg;base64,BB==".to_owned(),
            "CC".to_owned()
        ]
    );
    assert!(extract_inline_images(&load("{}")).is_empty());
}

#[test]
fn file_ids_land_in_metadata_metadata_file_ids() {
    let input = ChatBodyInput {
        app_code: "app".to_owned(),
        question: "q".to_owned(),
        model: "m".to_owned(),
        user_nid: "u".to_owned(),
        clean_time: None,
        now: 1700000000,
        rand: "1".to_owned(),
        file_ids: vec!["F1".to_owned(), "F2".to_owned()],
    };
    let env = MapEnv::new();
    let r = build_chat_body(&input, &env);
    let v = py_loads(&r.json).expect("body JSON");
    let PyVal::Dict(d) = &v else { panic!("body") };
    let PyVal::Dict(md) = d.get("metadata").unwrap() else {
        panic!("metadata")
    };
    let PyVal::Dict(inner) = md.get("metadata").unwrap() else {
        panic!("inner")
    };
    let PyVal::List(ids) = inner.get("fileIds").unwrap() else {
        panic!("fileIds")
    };
    assert_eq!(
        ids,
        &vec![PyVal::Str("F1".to_owned()), PyVal::Str("F2".to_owned())]
    );
}

/// 平台真实响应的信封形态（2026-12-15 抓包：cloudapi 的 data 包一层）
#[test]
fn parses_platform_envelope() {
    let full = parse_upload_response(&load(
        r#"{"code":200,"success":true,"msg":null,"data":{"fileId":"5jDQQ2czIE","fileName":"image.png","suffix":"png","size":"168","ossUrl":"https://x/y.png"}}"#,
    ))
    .unwrap();
    assert_eq!(full.file_id, "5jDQQ2czIE");
    assert_eq!(full.file_name.as_deref(), Some("image.png"));
    assert_eq!(full.oss_url.as_deref(), Some("https://x/y.png"));
    // 被拒：success=false ⇒ 必须响亮失败（不许静默成空数组）
    let e = parse_upload_response(&load(
        r#"{"code":500,"success":false,"msg":"文件太大","data":null}"#,
    ))
    .unwrap_err();
    assert!(e.to_string().contains("文件太大"), "{e}");
}
