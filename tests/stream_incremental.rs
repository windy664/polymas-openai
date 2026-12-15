//! 判据：上游 SSE 必须**增量**消费 —— 第一块解析出的事件要在**读第二块之前**
//! 交给回调；回调返回 `false` 必须立刻停止读（关掉上游）。
//!
//! 反例（曾经的实现）：`Net::stream` 一次性读完再解析 ⇒ 首字节/首帧等到全部生成完。

use std::cell::Cell;
use std::rc::Rc;

use polymas::gateway::upstreamclient::{
    Net, NetResponse, NetStreamResponse, StreamItem, StreamReader, StreamStart, UpstreamClient,
    UpstreamError,
};
use polymas::protocol::pyjson::PyDict;
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::http::PostRequest;

struct IncReader {
    events: Rc<Cell<usize>>,
    reads: Rc<Cell<usize>>,
}

impl StreamReader for IncReader {
    fn next_chunk(&mut self) -> Result<Option<Vec<u8>>, UpstreamError> {
        let r = self.reads.get();
        self.reads.set(r + 1);
        match r {
            0 => Ok(Some(b"event:ANSWER\ndata:{\"text\":\"hi\"}\n\n".to_vec())),
            1 => {
                assert!(
                    self.events.get() >= 1,
                    "第二块之前必须已把第一块的事件交给回调（增量）"
                );
                Ok(None)
            }
            _ => Ok(None),
        }
    }
}

struct IncNet {
    events: Rc<Cell<usize>>,
    reads: Rc<Cell<usize>>,
}

impl Net for IncNet {
    fn post(&mut self, _req: &PostRequest) -> Result<NetResponse, UpstreamError> {
        unreachable!()
    }
    fn get(
        &mut self,
        _url: &str,
        _headers: &Vec<(String, String)>,
        _timeout: i64,
    ) -> Result<NetResponse, UpstreamError> {
        unreachable!()
    }
    fn stream(&mut self, _req: &PostRequest) -> Result<NetStreamResponse, UpstreamError> {
        unreachable!()
    }
    fn stream_reader(
        &mut self,
        _req: &PostRequest,
        _read_timeout: i64,
    ) -> Result<StreamStart, UpstreamError> {
        Ok(StreamStart {
            status: 200,
            headers: Vec::new(),
            reader: Box::new(IncReader {
                events: self.events.clone(),
                reads: self.reads.clone(),
            }),
        })
    }
}

#[test]
fn events_are_delivered_before_next_read() {
    let events = Rc::new(Cell::new(0));
    let reads = Rc::new(Cell::new(0));
    let mut client = UpstreamClient::new(
        UpstreamConfig::default(),
        Box::new(IncNet {
            events: events.clone(),
            reads: reads.clone(),
        }),
        None,
    );
    let body = PyDict::new();
    {
        let mut on = |item: StreamItem| -> Result<bool, UpstreamError> {
            if let StreamItem::Event((k, t)) = &item {
                assert_eq!(k, "answer");
                assert_eq!(t, "hi");
                events.set(events.get() + 1);
            }
            Ok(true)
        };
        client
            .chat_events_stream(&body, 10, 0, &mut on)
            .expect("stream 不该失败");
    }
    assert_eq!(events.get(), 1, "应收到一条 answer 事件");
    assert_eq!(reads.get(), 2, "读了两块（命中+EOF）");
}

#[test]
fn callback_false_stops_reading() {
    let events = Rc::new(Cell::new(0));
    let reads = Rc::new(Cell::new(0));
    let mut client = UpstreamClient::new(
        UpstreamConfig::default(),
        Box::new(IncNet {
            events: events.clone(),
            reads: reads.clone(),
        }),
        None,
    );
    let body = PyDict::new();
    let mut on = |item: StreamItem| -> Result<bool, UpstreamError> {
        if let StreamItem::Event(_) = item {
            events.set(events.get() + 1);
        }
        Ok(false)
    };
    client
        .chat_events_stream(&body, 10, 0, &mut on)
        .expect("stream 不该失败");
    assert_eq!(events.get(), 1);
    assert_eq!(reads.get(), 1, "回调说停 ⇒ 不许再读第二块");
}
