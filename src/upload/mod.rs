//! upload —— 课件图片上传客户端 + ID 归一（**净新增**，TS 无前身；见 docs §7.5.1）。
//!
//! 链路（前端 bundle 实测）：本地文件 --multipart--> `/basic-resource/file/upload`
//!   --响应--> `{fileId, bizId, ossUrl, fileName, suffix, size}`
//!   --提交--> `fileIds: string[]`（业务接口）/ `files: [{fileId, type}]`（AI 开放接口）。
//!
//! ⭐ 四条纪律：
//!   ① `fileId` 空退 `bizId`，再空 **报错**（不许静默成空数组）。
//!   ② 上限：附件 ≤ 5 个；单文件体积由调用方给（图标 5MB / 技能面板 100MB）。
//!   ③ 传输注入（判据不触网）；multipart 字节逐字节可对拍。
//!   ④ 不猜字段名：form 文件名固定 `file`（SDK `append({files})` 的封装结果待真机确认）。

use crate::protocol::pyjson::{PyDict, PyVal, py_loads, py_truthy};
use crate::protocol::pystr::py_str;

pub const UPLOAD_PATH: &str = "/basic-resource/file/upload";
pub const MAX_ATTACHMENTS: usize = 5;
/// 未显式给上限时的保守值（图标 5MB）。
pub const DEFAULT_MAX_BYTES: usize = 5 * 1024 * 1024;

#[derive(Debug, Clone, PartialEq)]
pub enum UploadError {
    /// 文件对象不是 dict / 既无 fileId 也无 bizId
    MissingFileId {
        index: usize,
    },
    /// 附件数量超过上限
    TooManyAttachments {
        n: usize,
        max: usize,
    },
    /// 单文件超过体积上限
    FileTooLarge {
        bytes: usize,
        max: usize,
    },
    /// 响应不是合法 JSON / 不是 dict
    BadResponse(String),
    Transport(String),
}

impl std::fmt::Display for UploadError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::MissingFileId { index } => write!(f, "第 {index} 个文件缺少 fileId/bizId"),
            Self::TooManyAttachments { n, max } => write!(f, "附件 {n} 个，超过上限 {max}"),
            Self::FileTooLarge { bytes, max } => write!(f, "文件 {bytes} 字节，超过上限 {max}"),
            Self::BadResponse(m) => write!(f, "上传响应非法：{m}"),
            Self::Transport(m) => write!(f, "上传传输失败：{m}"),
        }
    }
}

impl std::error::Error for UploadError {}

/// 一条上传结果（响应里的可用字段；缺失 ⇒ None）。
#[derive(Debug, Clone, PartialEq)]
pub struct UploadResult {
    pub file_id: String,
    pub biz_id: Option<String>,
    pub uuid: Option<String>,
    pub oss_url: Option<String>,
    pub file_name: Option<String>,
    pub size: Option<PyVal>,
    pub suffix: Option<String>,
}

fn field_str(d: &PyDict, k: &str) -> Option<String> {
    match d.get(k) {
        Some(v) if py_truthy(v) => Some(py_str(v)),
        _ => None,
    }
}

/// `fileId` 空 ⇒ `bizId`；都空 ⇒ None。
pub fn normalize_file_id(v: &PyVal) -> Option<String> {
    let PyVal::Dict(d) = v else {
        return None;
    };
    if let Some(id) = field_str(d, "fileId") {
        return Some(id);
    }
    field_str(d, "bizId")
}

/// 从文件对象数组取扁平 ID 列表（`fileIds: string[]`）。
pub fn fill_file_ids(files: &[PyVal]) -> Result<Vec<String>, UploadError> {
    if files.len() > MAX_ATTACHMENTS {
        return Err(UploadError::TooManyAttachments {
            n: files.len(),
            max: MAX_ATTACHMENTS,
        });
    }
    let mut out: Vec<String> = Vec::new();
    for (i, f) in files.iter().enumerate() {
        match normalize_file_id(f) {
            Some(id) => out.push(id),
            None => return Err(UploadError::MissingFileId { index: i }),
        }
    }
    Ok(out)
}

// ── multipart ──────────────────────────────────────────────────────────

/// 一个待上传的文件（字节 + 名字 + MIME）。
pub struct UploadFile {
    pub name: String,
    pub mime: String,
    pub bytes: Vec<u8>,
}

pub fn multipart_content_type(boundary: &str) -> String {
    format!("multipart/form-data; boundary={boundary}")
}

/// 构造 multipart body（**确定性字节**：字段按传入顺序；文件字段名固定 `file`）。
pub fn build_multipart(boundary: &str, fields: &[(String, String)], file: &UploadFile) -> Vec<u8> {
    fn push(out: &mut Vec<u8>, s: &str) {
        out.extend_from_slice(s.as_bytes());
    }
    let mut out: Vec<u8> = Vec::new();
    for (k, v) in fields {
        push(&mut out, &format!("--{boundary}\r\n"));
        push(
            &mut out,
            &format!("Content-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n"),
        );
    }
    push(&mut out, &format!("--{boundary}\r\n"));
    push(
        &mut out,
        &format!(
            "Content-Disposition: form-data; name=\"file\"; filename=\"{}\"\r\n",
            file.name
        ),
    );
    push(&mut out, &format!("Content-Type: {}\r\n\r\n", file.mime));
    out.extend_from_slice(&file.bytes);
    push(&mut out, "\r\n");
    push(&mut out, &format!("--{boundary}--\r\n"));
    out
}

/// 解析上传响应（dict）。
///
/// ⚠️ 平台真实响应是**信封**：`{code,msg,success,data:{fileId,…}}`（2026-12-15 抓包确认）；
/// 也保留扁平形态（`{fileId,…}`）以兼容旧实现/判据。
pub fn parse_upload_response(v: &PyVal) -> Result<UploadResult, UploadError> {
    let PyVal::Dict(top) = v else {
        return Err(UploadError::BadResponse("不是 dict".to_owned()));
    };
    if let Some(PyVal::Bool(false)) = top.get("success") {
        let msg = field_str(top, "msg").unwrap_or_else(|| "未知错误".to_owned());
        return Err(UploadError::BadResponse(format!("上传被拒：{msg}")));
    }
    let flat = top.get("fileId").is_some() || top.get("bizId").is_some();
    let d = if flat {
        top
    } else {
        match top.get("data") {
            Some(PyVal::Dict(inner)) => inner,
            _ => top,
        }
    };
    let file_id = field_str(d, "fileId");
    let biz_id = field_str(d, "bizId");
    let id = match file_id.or_else(|| biz_id.clone()) {
        Some(x) => x,
        None => {
            return Err(UploadError::BadResponse("响应缺少 fileId/bizId".to_owned()));
        }
    };
    Ok(UploadResult {
        file_id: id,
        biz_id,
        uuid: field_str(d, "uuid"),
        oss_url: field_str(d, "ossUrl"),
        file_name: field_str(d, "fileName"),
        size: d.get("size").filter(|v| py_truthy(v)).cloned(),
        suffix: field_str(d, "suffix"),
    })
}

// ── 传输 ───────────────────────────────────────────────────────────────

#[derive(Debug, Clone, PartialEq)]
pub struct MultipartRequest {
    pub url: String,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
    pub timeout: i64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct MultipartResponse {
    pub status: i64,
    pub body: Vec<u8>,
}

pub trait UploadTransport {
    fn post_multipart(&mut self, req: &MultipartRequest) -> Result<MultipartResponse, UploadError>;
}

pub struct UploadClient<'a> {
    pub base_url: String,
    pub boundary: String,
    pub timeout: i64,
    pub max_bytes: usize,
    pub folder_id: Option<String>,
    pub headers: Vec<(String, String)>,
    pub transport: &'a mut dyn UploadTransport,
}

impl UploadClient<'_> {
    fn url(&self) -> String {
        let mut u = format!("{}{UPLOAD_PATH}", self.base_url);
        if let Some(f) = &self.folder_id {
            u.push_str(&format!("?folderId={f}&hidden=false"));
        }
        u
    }

    /// 上传一个文件；先查体积上限，再发 multipart，最后解析响应。
    pub fn upload(
        &mut self,
        file: &UploadFile,
        fields: &[(String, String)],
    ) -> Result<UploadResult, UploadError> {
        if file.bytes.len() > self.max_bytes {
            return Err(UploadError::FileTooLarge {
                bytes: file.bytes.len(),
                max: self.max_bytes,
            });
        }
        let body = build_multipart(&self.boundary, fields, file);
        let req = MultipartRequest {
            url: self.url(),
            headers: self.headers.clone(),
            body,
            timeout: self.timeout,
        };
        let resp = self.transport.post_multipart(&req)?;
        if !(200..300).contains(&resp.status) {
            return Err(UploadError::Transport(format!("HTTP {}", resp.status)));
        }
        let text = String::from_utf8_lossy(&resp.body);
        let parsed = py_loads(&text).map_err(|e| UploadError::BadResponse(format!("{e:?}")))?;
        parse_upload_response(&parsed)
    }
}

// ── 入站图片抽取（§7.5.1 四.3）────────────────────────────────────────

/// 从 OpenAI 消息里抽 **带真实载荷**的图片（`image_url` / `image` / `input_image`）。
///
/// 只认三种 part 形状；没有载荷（只有 `type` 标记）的不算。
pub fn extract_inline_images(messages: &PyVal) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let PyVal::List(msgs) = messages else {
        return out;
    };
    for m in msgs {
        let PyVal::Dict(md) = m else { continue };
        let Some(c) = md.get("content") else { continue };
        let PyVal::List(parts) = c else { continue };
        for part in parts {
            let PyVal::Dict(pd) = part else { continue };
            let Some(PyVal::Str(kind)) = pd.get("type") else {
                continue;
            };
            let payload = match kind.as_str() {
                "image_url" => match pd.get("image_url") {
                    Some(PyVal::Str(s)) => Some(s.clone()),
                    Some(PyVal::Dict(d)) => match d.get("url") {
                        Some(PyVal::Str(s)) => Some(s.clone()),
                        _ => None,
                    },
                    _ => None,
                },
                "input_image" => match pd.get("image_url") {
                    Some(PyVal::Str(s)) => Some(s.clone()),
                    Some(PyVal::Dict(d)) => match d.get("url") {
                        Some(PyVal::Str(s)) => Some(s.clone()),
                        _ => None,
                    },
                    _ => None,
                },
                "image" => match pd.get("image") {
                    Some(PyVal::Str(s)) => Some(s.clone()),
                    Some(PyVal::Dict(d)) => ["url", "data", "base64"].iter().find_map(|k| match d
                        .get(k)
                    {
                        Some(PyVal::Str(s)) if !s.is_empty() => Some(s.clone()),
                        _ => None,
                    }),
                    _ => None,
                },
                _ => None,
            };
            if let Some(p) = payload
                && !p.is_empty()
            {
                out.push(p);
            }
        }
    }
    out
}
