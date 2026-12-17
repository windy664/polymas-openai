//! 判据：空答复时的「上游原始响应留痕」（`gateway::updiag`）。
//!
//! 2026-12-17 用户要求：125 条 `empty_answer` 只写「上游未返回任何内容」，
//! 分不清空流 / 限流 / 审核 / 非 SSE JSON。留痕必须能回答：
//! 状态码、content-type、字节数、事件数、前 512 字节原文。
use polymas::gateway::updiag;

fn ct(s: &str) -> Vec<(String, String)> {
    vec![("Content-Type".to_owned(), s.to_owned())]
}

#[test]
fn records_status_bytes_and_head() {
    updiag::begin(200, &ct("application/json"));
    updiag::push(b"{\"code\":500,\"msg\":\"\xe9\x99\x90\xe6\xb5\x81\"}");
    let d = updiag::snapshot();
    assert!(d.active);
    assert_eq!(d.status, 200);
    assert_eq!(d.content_type, "application/json");
    assert_eq!(d.bytes, 27);
    assert_eq!(d.events, 0, "没解析出 SSE 事件");
    assert!(
        d.head_text().contains("\"code\":500"),
        "头部原文丢了：{:?}",
        d.head_text()
    );
    assert!(d.shape().contains("27 字节"));
}

#[test]
fn head_is_capped_at_512_and_flags_truncation() {
    updiag::begin(200, &ct("text/event-stream"));
    let big = vec![b'x'; 600];
    updiag::push(&big);
    let d = updiag::snapshot();
    assert_eq!(d.bytes, 600, "字节数要统计全量，不是只数头部");
    assert_eq!(d.head.len(), 512, "只留前 512 字节");
    assert!(
        d.head_truncated,
        "超长必须标出来（否则会以为上游就发了这么多）"
    );
}

#[test]
fn events_are_counted_and_begin_resets() {
    updiag::begin(200, &ct("text/event-stream"));
    updiag::push(b"event:ANSWER\ndata:{}\n\n");
    updiag::event();
    let d = updiag::snapshot();
    assert_eq!(d.events, 1);

    // 下一个请求必须从零开始（thread-local 不能带着上一轮的头）
    updiag::begin(502, &[]);
    let d2 = updiag::snapshot();
    assert!(d2.active);
    assert_eq!(d2.status, 502);
    assert_eq!(d2.bytes, 0);
    assert_eq!(d2.events, 0);
    assert!(d2.head.is_empty());
    assert!(d2.content_type.is_empty());
}

#[test]
fn no_upstream_call_means_inactive() {
    // 全新线程 ⇒ 没有 begin ⇒ active=false（调用方据此决定要不要写 trace）
    std::thread::spawn(|| {
        let d = updiag::snapshot();
        assert!(!d.active);
    })
    .join()
    .unwrap();
}

// ── 接线判据：调用方真的把「响应头 / 字节 / 事件」记进来了 ──────────────────
//   （只测 updiag 模块本身不够：变异「流式路径不调 begin」必须能红）

mod wiring {
    use polymas::gateway::upstreamclient::{
        Net, NetResponse, NetStreamResponse, StreamReader, StreamStart, UpstreamClient,
        UpstreamError,
    };
    use polymas::protocol::pyjson::{PyDict, PyVal};
    use polymas::upstream::config::UpstreamConfig;
    use polymas::upstream::http::PostRequest;

    struct ChunkNet {
        chunks: Vec<Vec<u8>>,
    }

    fn headers() -> Vec<(String, String)> {
        vec![("Content-Type".to_owned(), "text/event-stream".to_owned())]
    }

    impl Net for ChunkNet {
        fn post(&mut self, _r: &PostRequest) -> Result<NetResponse, UpstreamError> {
            unreachable!()
        }
        fn get(
            &mut self,
            _u: &str,
            _h: &Vec<(String, String)>,
            _t: i64,
        ) -> Result<NetResponse, UpstreamError> {
            unreachable!()
        }
        fn stream(&mut self, _r: &PostRequest) -> Result<NetStreamResponse, UpstreamError> {
            Ok(NetStreamResponse {
                status: 200,
                headers: headers(),
                chunks: self.chunks.clone(),
            })
        }
        fn stream_reader(
            &mut self,
            _r: &PostRequest,
            _t: i64,
        ) -> Result<StreamStart, UpstreamError> {
            struct R(Vec<Vec<u8>>);
            impl StreamReader for R {
                fn next_chunk(&mut self) -> Result<Option<Vec<u8>>, UpstreamError> {
                    if self.0.is_empty() {
                        Ok(None)
                    } else {
                        Ok(Some(self.0.remove(0)))
                    }
                }
            }
            Ok(StreamStart {
                status: 200,
                headers: headers(),
                reader: Box::new(R(self.chunks.clone())),
            })
        }
    }

    fn body() -> PyDict {
        let mut b = PyDict::new();
        b.set("question", PyVal::Str("hi".to_owned()));
        b
    }

    fn frame() -> Vec<u8> {
        b"event:ANSWER\ndata:{\"text\":\"hi\"}\n\n".to_vec()
    }

    #[test]
    fn stream_path_records_shape() {
        let mut c = UpstreamClient::new(
            UpstreamConfig::default(),
            Box::new(ChunkNet {
                chunks: vec![frame()],
            }),
            None,
        );
        let mut got = 0;
        c.chat_events_stream(&body(), 10, 10, &mut |_item| {
            got += 1;
            Ok(true)
        })
        .unwrap();
        assert_eq!(got, 1, "桩必须吐出一条事件");
        let d = polymas::gateway::updiag::snapshot();
        assert!(d.active, "流式路径没调 updiag::begin ⇒ 空答复无法诊断");
        assert_eq!(d.status, 200);
        assert_eq!(d.content_type, "text/event-stream");
        assert!(d.bytes >= frame().len());
        assert_eq!(d.events, 1);
    }

    #[test]
    fn once_path_records_shape() {
        let mut c = UpstreamClient::new(
            UpstreamConfig::default(),
            Box::new(ChunkNet {
                chunks: vec![frame()],
            }),
            None,
        );
        let evs = c.chat_events(&body(), 10).unwrap();
        assert_eq!(evs.len(), 1);
        let d = polymas::gateway::updiag::snapshot();
        assert!(d.active, "一次性路径没调 updiag::begin");
        assert_eq!(d.status, 200);
        assert!(d.bytes >= frame().len());
        assert_eq!(d.events, 1);
    }

    #[test]
    fn empty_stream_is_visible_as_zero_bytes() {
        // 生产里最想区分的一类：200 + 0 字节 + 0 事件
        let mut c = UpstreamClient::new(
            UpstreamConfig::default(),
            Box::new(ChunkNet { chunks: vec![] }),
            None,
        );
        c.chat_events_stream(&body(), 10, 10, &mut |_i| Ok(true))
            .unwrap();
        let d = polymas::gateway::updiag::snapshot();
        assert!(d.active);
        assert_eq!(d.bytes, 0);
        assert_eq!(d.events, 0);
        assert!(d.shape().contains("0 字节 / 0 事件"));
    }
}
