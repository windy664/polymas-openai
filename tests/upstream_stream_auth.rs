//! 判据：聊天流遇到 401 必须**先续期再重试**（2026-12-16 事故）。
//!
//! 事故形状：聊天流不检查 HTTP 状态码 ⇒ 401 被当成「空答复」⇒ 客户端只看到
//! 502「上游未返回任何内容」，而且**永远不触发续期**（凭证过期后整站不可用）。
use std::cell::RefCell;

use polymas::gateway::upstreamclient::{
    Net, NetResponse, NetStreamResponse, StreamReader, StreamStart, UpstreamClient, UpstreamError,
};
use polymas::protocol::pyjson::{PyDict, PyVal};
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::http::PostRequest;

struct StubNet {
    statuses: Vec<i64>,
    calls: RefCell<usize>,
}

impl Net for StubNet {
    fn post(&mut self, _req: &PostRequest) -> Result<NetResponse, UpstreamError> {
        unreachable!()
    }
    fn get(
        &mut self,
        _url: &str,
        _h: &Vec<(String, String)>,
        _t: i64,
    ) -> Result<NetResponse, UpstreamError> {
        unreachable!()
    }
    fn stream(&mut self, _r: &PostRequest) -> Result<NetStreamResponse, UpstreamError> {
        let i = {
            let mut c = self.calls.borrow_mut();
            let i = *c;
            *c += 1;
            i
        };
        let status = self.statuses.get(i).copied().unwrap_or(200);
        Ok(NetStreamResponse {
            status,
            headers: Vec::new(),
            chunks: Vec::new(),
        })
    }
    fn stream_reader(&mut self, _r: &PostRequest, _t: i64) -> Result<StreamStart, UpstreamError> {
        let i = {
            let mut c = self.calls.borrow_mut();
            let i = *c;
            *c += 1;
            i
        };
        let status = self.statuses.get(i).copied().unwrap_or(200);
        struct R;
        impl StreamReader for R {
            fn next_chunk(&mut self) -> Result<Option<Vec<u8>>, UpstreamError> {
                Ok(None)
            }
        }
        Ok(StreamStart {
            status,
            headers: Vec::new(),
            reader: Box::new(R),
        })
    }
}

fn client(statuses: Vec<i64>) -> (UpstreamClient, std::rc::Rc<RefCell<usize>>) {
    let refreshed = std::rc::Rc::new(RefCell::new(0usize));
    let r2 = refreshed.clone();
    let refresh: polymas::gateway::upstreamclient::RefreshFn =
        Box::new(move |_cfg: &mut UpstreamConfig| {
            *r2.borrow_mut() += 1;
            true
        });
    let net = StubNet {
        statuses,
        calls: RefCell::new(0),
    };
    (
        UpstreamClient::new(UpstreamConfig::default(), Box::new(net), Some(refresh)),
        refreshed,
    )
}

fn body() -> PyDict {
    let mut b = PyDict::new();
    b.set("question", PyVal::Str("hi".to_owned()));
    b
}

#[test]
fn stream_401_triggers_refresh_and_retry() {
    let (mut c, refreshed) = client(vec![401, 200]);
    let mut n = 0;
    c.chat_events_stream(&body(), 30, 30, &mut |_it| {
        n += 1;
        Ok(true)
    })
    .expect("续期后应成功");
    assert_eq!(*refreshed.borrow(), 1, "必须只续期一次");
    assert_eq!(n, 0, "空流没有事件");
}

#[test]
fn stream_401_without_refresh_success_is_an_auth_error() {
    let (mut c, refreshed) = client(vec![401, 401]);
    let e = c
        .chat_events_stream(&body(), 30, 30, &mut |_it| Ok(true))
        .unwrap_err();
    assert_eq!(*refreshed.borrow(), 1);
    assert!(e.to_string().contains("凭证已作废"), "{e}");
}

#[test]
fn non_200_is_not_mistaken_for_empty_answer() {
    let (mut c, _) = client(vec![500]);
    let e = c
        .chat_events_stream(&body(), 30, 30, &mut |_it| Ok(true))
        .unwrap_err();
    assert!(e.to_string().contains("500"), "错误里必须带状态码：{e}");
}
