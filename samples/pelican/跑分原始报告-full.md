# 产物跑分报告（网关层 / 题目层）

生成时间：2026-12-01 10:56:57

> 网关层 = **网关的成绩**（题目无关：产物是否完整、可跑、忠实透传）
> 题目层 = **上游模型的成绩**（这道题上画得好不好）

## 网关层（主分）

| 用例 | 题 | 耗时 | 通过 | 得分 | 失败项 |
|---|---|---|---|---|---|
| agent/svg | svg | 46.8s | 8/8 | 100% | — |
| agent/html2d | html2d | 138.7s | 8/8 | 100% | — |
| agent/threejs | threejs | 133.2s | 8/8 | 100% | — |
| agent-glm/svg | svg | 62.1s | 8/8 | 100% | — |
| agent-glm/html2d | html2d | 0s | None/None | 0% | — |
| agent-glm/threejs | threejs | 0s | None/None | 0% | — |
| agent-qwen/svg | svg | 123.2s | 7/8 | 88% | SVG 是合法 XML |
| agent-qwen/html2d | html2d | 0s | None/None | 0% | — |
| agent-qwen/threejs | threejs | 0s | None/None | 0% | — |
| map/svg | svg | 74.5s | 8/8 | 100% | — |
| map/html2d | html2d | 50.7s | None/None | 0% | — |
| map/threejs | threejs | 124.6s | None/None | 0% | — |

## 题目层（上游成绩）

| 用例 | 题 | 通过 | 得分 | 失败项 |
|---|---|---|---|---|
| agent/svg | svg | 6/9 | 67% | 有腿/脚、有踏板/曲柄、腿连着踏板（距离够近） |
| agent/html2d | html2d | 9/14 | 64% | 车轮与踏板联动、腿部与车轮联动、有喙、鸟身没沉到轮轴以下、腿连着踏板（距离够近） |
| agent/threejs | threejs | 4/5 | 80% | 车轮与踏板联动（角度同源） |
| agent-glm/svg | svg | 6/9 | 67% | 有腿/脚、有踏板/曲柄、腿连着踏板（距离够近） |
| agent-glm/html2d | html2d | None/None | 0% | — |
| agent-glm/threejs | threejs | None/None | 0% | — |
| agent-qwen/svg | svg | 0/9 | 0% | 有两只轮子、两轮同径、两轮同高、有车架结构、鸟身有元素、有喙、有腿/脚、有踏板/曲柄、腿连着踏板（距离够近） |
| agent-qwen/html2d | html2d | None/None | 0% | — |
| agent-qwen/threejs | threejs | None/None | 0% | — |
| map/svg | svg | 4/9 | 44% | 鸟身有元素、有喙、有腿/脚、有踏板/曲柄、腿连着踏板（距离够近） |
| map/html2d | html2d | None/None | 0% | — |
| map/threejs | threejs | None/None | 0% | — |

## 流式对照（网关层判据：流式产物 == 非流式产物？）

| 用例 | 题 | 流式耗时 | TTFT | 产物一致 | 流式层得分 |
|---|---|---|---|---|---|
| agent/svg | svg | 67.5s | 52.39s | ✅ | 8/8 |
| agent/html2d | html2d | 219.0s | 192.14s | ✅ | 8/8 |
| agent/threejs | threejs | 117.4s | 92.92s | ✅ | 8/8 |
| agent-glm/svg | svg | 64.9s | 22.02s | ✅ | 8/8 |
| agent-glm/html2d | html2d | 906.6s | Nones | ❌ | None/None |
| agent-glm/threejs | threejs | 399.2s | 347.06s | ❌ | None/None |
| agent-qwen/svg | svg | 179.0s | 126.09s | ✅ | 8/8 |
| agent-qwen/html2d | html2d | 817.4s | 734.83s | ❌ | None/None |
| agent-qwen/threejs | threejs | 685.1s | 551.93s | ❌ | None/None |
| map/svg | svg | 284.4s | 91.58s | ❌ | 4/8 |
| map/html2d | html2d | 30.5s | 30.51s | ❌ | None/None |
| map/threejs | threejs | 133.4s | 133.4s | ❌ | None/None |

## 明细

### agent / svg  (46.8s, 8350 字符产物, 思考 4850 字)

- 渲染：JS 错误 0，网络错误 0，主体像素占比 0.7899，运动证据 []

**网关层**

- ✅ `产物非空` (structural) 8350 字符
- ✅ `单个完整代码块` (structural) 代码块数=1 语言=svg
- ✅ `没有被省略号截断` (structural) 无占位符
- ✅ `无乱码` (structural) UTF-8 正常
- ✅ `SVG 是合法 XML` (structural) XML 合法
- ✅ `渲染无 JS 报错` (behavioral) 无
- ✅ `无资源加载失败` (behavioral) 无
- ✅ `画面非空` (behavioral) 非背景像素占比=0.7899（色数=8356）

**题目层**

- ✅ `有两只轮子` (behavioral) 半径>0 的圆=21，识别出轮子=True
- ✅ `两轮同径` (behavioral) r1=88.0 r2=88.0
- ✅ `两轮同高` (behavioral) cy1=450.0 cy2=450.0
- ✅ `有车架结构` (behavioral) path/line/polygon 合计=56
- ➖ `车轮与踏板联动` (behavioral) 没找到联动证据
- ➖ `腿部与车轮联动` (behavioral) 没找到联动证据
- ✅ `鸟身有元素` (behavioral) 匹配 body/bird/pelican 的元素=1
- ✅ `有喙` (behavioral) 匹配 beak/bill 的元素=1
- ❌ `有腿/脚` (behavioral) 匹配 leg/foot 的元素=0
- ❌ `有踏板/曲柄` (behavioral) 匹配 pedal/crank 的元素=0
- ❌ `腿连着踏板（距离够近）` (behavioral) 腿或踏板元素没被识别到

### agent / html2d  (138.7s, 15292 字符产物, 思考 72659 字)

- 渲染：JS 错误 0，网络错误 0，主体像素占比 0.9498，运动证据 ['截图差分 0.21108', 'DOM transform 变化']

**网关层**

- ✅ `产物非空` (structural) 15292 字符
- ✅ `单个完整代码块` (structural) 代码块数=1 语言=html
- ✅ `没有被省略号截断` (structural) 无占位符
- ✅ `无乱码` (structural) UTF-8 正常
- ✅ `是完整 HTML 文档` (structural) 找到 <html>/<body>
- ✅ `渲染无 JS 报错` (behavioral) 无
- ✅ `无资源加载失败` (behavioral) 无
- ✅ `画面非空` (behavioral) 非背景像素占比=0.9498（色数=11180）

**题目层**

- ✅ `有两只轮子` (behavioral) 半径>0 的圆=19，识别出轮子=True
- ✅ `两轮同径` (behavioral) r1=72.0 r2=72.0
- ✅ `两轮同高` (behavioral) cy1=0.0 cy2=0.0
- ✅ `有车架结构` (behavioral) path/line/polygon 合计=48
- ❌ `车轮与踏板联动` (behavioral) 没找到联动证据
- ❌ `腿部与车轮联动` (behavioral) 没找到联动证据
- ✅ `背景在滚动` (behavioral) bg 层在动=True 背景动画=0 条
- ✅ `鸟身有元素` (behavioral) 匹配 body/bird/pelican 的元素=2
- ❌ `有喙` (behavioral) 匹配 beak/bill 的元素=0
- ✅ `有腿/脚` (behavioral) 匹配 leg/foot 的元素=4
- ✅ `有踏板/曲柄` (behavioral) 匹配 pedal/crank 的元素=2
- ❌ `鸟身没沉到轮轴以下` (behavioral) 鸟身下沿=296 轮心y=0
- ✅ `鸟身没飘离车身` (behavioral) 鸟身下沿=296 轮心y=0
- ❌ `腿连着踏板（距离够近）` (behavioral) 腿与踏板最近距离=431px（阈值 45）

### agent / threejs  (133.2s, 21194 字符产物, 思考 56930 字)

- 渲染：JS 错误 0，网络错误 0，主体像素占比 0.8081，运动证据 ['截图差分 0.02818']

**网关层**

- ✅ `产物非空` (structural) 21194 字符
- ✅ `单个完整代码块` (structural) 代码块数=1 语言=html
- ✅ `没有被省略号截断` (structural) 无占位符
- ✅ `无乱码` (structural) UTF-8 正常
- ✅ `是完整 HTML 文档` (structural) 找到 <html>/<body>
- ✅ `渲染无 JS 报错` (behavioral) 无
- ✅ `无资源加载失败` (behavioral) 无
- ✅ `画面非空` (behavioral) 非背景像素占比=0.8081（色数=13902）

**题目层**

- ✅ `Three.js 已接入` (behavioral+static) window.THREE=False 源码引用 THREE=True
- ✅ `3D 场景在动` (behavioral) 逐帧差分 max=0.02818（WebGL 读回空白 ⇒ 只能靠截图差分）
- ✅ `有动画循环` (static) 找到 setAnimationLoop/requestAnimationFrame
- ❌ `车轮与踏板联动（角度同源）` (static) 没找到「轮角由踏板角派生」这类写法
- ✅ `有交互相机（启发式）` (static) 源码里有 controls/指针事件

### agent-glm / svg  (62.1s, 8350 字符产物, 思考 998 字)

- 渲染：JS 错误 0，网络错误 0，主体像素占比 0.7899，运动证据 []

**网关层**

- ✅ `产物非空` (structural) 8350 字符
- ✅ `单个完整代码块` (structural) 代码块数=1 语言=svg
- ✅ `没有被省略号截断` (structural) 无占位符
- ✅ `无乱码` (structural) UTF-8 正常
- ✅ `SVG 是合法 XML` (structural) XML 合法
- ✅ `渲染无 JS 报错` (behavioral) 无
- ✅ `无资源加载失败` (behavioral) 无
- ✅ `画面非空` (behavioral) 非背景像素占比=0.7899（色数=8350）

**题目层**

- ✅ `有两只轮子` (behavioral) 半径>0 的圆=21，识别出轮子=True
- ✅ `两轮同径` (behavioral) r1=88.0 r2=88.0
- ✅ `两轮同高` (behavioral) cy1=450.0 cy2=450.0
- ✅ `有车架结构` (behavioral) path/line/polygon 合计=56
- ➖ `车轮与踏板联动` (behavioral) 没找到联动证据
- ➖ `腿部与车轮联动` (behavioral) 没找到联动证据
- ✅ `鸟身有元素` (behavioral) 匹配 body/bird/pelican 的元素=1
- ✅ `有喙` (behavioral) 匹配 beak/bill 的元素=1
- ❌ `有腿/脚` (behavioral) 匹配 leg/foot 的元素=0
- ❌ `有踏板/曲柄` (behavioral) 匹配 pedal/crank 的元素=0
- ❌ `腿连着踏板（距离够近）` (behavioral) 腿或踏板元素没被识别到

### agent-glm / html2d  (0s, None 字符产物, 思考 None 字)

- ❌ 请求失败：TimeoutError: timed out

### agent-glm / threejs  (0s, None 字符产物, 思考 None 字)

- ❌ 请求失败：TimeoutError: timed out

### agent-qwen / svg  (123.2s, 546 字符产物, 思考 8358 字)

- 渲染：JS 错误 0，网络错误 0，主体像素占比 0.5124，运动证据 []

**网关层**

- ✅ `产物非空` (structural) 546 字符
- ✅ `单个完整代码块` (structural) 代码块数=1 语言=svg
- ✅ `没有被省略号截断` (structural) 无占位符
- ✅ `无乱码` (structural) UTF-8 正常
- ❌ `SVG 是合法 XML` (structural) 没找到 <svg>…</svg>
- ✅ `渲染无 JS 报错` (behavioral) 无
- ✅ `无资源加载失败` (behavioral) 无
- ✅ `画面非空` (behavioral) 非背景像素占比=0.5124（色数=438）

**题目层**

- ❌ `有两只轮子` (behavioral) 半径>0 的圆=1，识别出轮子=False
- ❌ `两轮同径` (behavioral) 轮子不足 2 只，无法比
- ❌ `两轮同高` (behavioral) 轮子不足 2 只，无法比
- ❌ `有车架结构` (behavioral) path/line/polygon 合计=0
- ➖ `车轮与踏板联动` (behavioral) 没找到联动证据
- ➖ `腿部与车轮联动` (behavioral) 没找到联动证据
- ❌ `鸟身有元素` (behavioral) 匹配 body/bird/pelican 的元素=0
- ❌ `有喙` (behavioral) 匹配 beak/bill 的元素=0
- ❌ `有腿/脚` (behavioral) 匹配 leg/foot 的元素=0
- ❌ `有踏板/曲柄` (behavioral) 匹配 pedal/crank 的元素=0
- ❌ `腿连着踏板（距离够近）` (behavioral) 腿或踏板元素没被识别到

### agent-qwen / html2d  (0s, None 字符产物, 思考 None 字)

- ❌ 请求失败：TimeoutError: timed out

### agent-qwen / threejs  (0s, None 字符产物, 思考 None 字)

- ❌ 请求失败：TimeoutError: timed out

### map / svg  (74.5s, 2466 字符产物, 思考 0 字)

- 渲染：JS 错误 0，网络错误 0，主体像素占比 0.0649，运动证据 []

**网关层**

- ✅ `产物非空` (structural) 2466 字符
- ✅ `单个完整代码块` (structural) 代码块数=1 语言=svg
- ✅ `没有被省略号截断` (structural) 无占位符
- ✅ `无乱码` (structural) UTF-8 正常
- ✅ `SVG 是合法 XML` (structural) XML 合法
- ✅ `渲染无 JS 报错` (behavioral) 无
- ✅ `无资源加载失败` (behavioral) 无
- ✅ `画面非空` (behavioral) 非背景像素占比=0.0649（色数=1240）

**题目层**

- ✅ `有两只轮子` (behavioral) 半径>0 的圆=4，识别出轮子=True
- ✅ `两轮同径` (behavioral) r1=50.0 r2=50.0
- ✅ `两轮同高` (behavioral) cy1=320.0 cy2=320.0
- ✅ `有车架结构` (behavioral) path/line/polygon 合计=11
- ➖ `车轮与踏板联动` (behavioral) 没找到联动证据
- ➖ `腿部与车轮联动` (behavioral) 没找到联动证据
- ❌ `鸟身有元素` (behavioral) 匹配 body/bird/pelican 的元素=0
- ❌ `有喙` (behavioral) 匹配 beak/bill 的元素=0
- ❌ `有腿/脚` (behavioral) 匹配 leg/foot 的元素=0
- ❌ `有踏板/曲柄` (behavioral) 匹配 pedal/crank 的元素=0
- ❌ `腿连着踏板（距离够近）` (behavioral) 腿或踏板元素没被识别到

### map / html2d  (50.7s, None 字符产物, 思考 None 字)

- ❌ 请求失败：{"error": {"message": "图谱课上游报错：Run failed: Traceback (most recent call last):\n  File \"/var/sandbox/sandbox-python/tmp/9088c9ef_14d9_4fd7_ae79_e04278486405.py\", line 48, in <module>\n  File \"<string>\", line 15, in <module>\n  File \"<string>\", line 5, in main\n  File \"/usr/local/lib/python3.10/json/__init__.py\", line 346, in loads\n    return _default_decoder.decode(s)\n  File \"/usr/local/lib/python3.10/json/decoder.py\", line 337, in decode\n    obj, end = self.raw_decode(s, idx=_w(s, 0

### map / threejs  (124.6s, None 字符产物, 思考 None 字)

- ❌ 请求失败：{"error": {"message": "图谱课上游报错：Run failed: Traceback (most recent call last):\n  File \"/var/sandbox/sandbox-python/tmp/6c6756cd_5cb4_4e8b_85cd_fc6cbf38482d.py\", line 48, in <module>\n  File \"<string>\", line 15, in <module>\n  File \"<string>\", line 5, in main\n  File \"/usr/local/lib/python3.10/json/__init__.py\", line 346, in loads\n    return _default_decoder.decode(s)\n  File \"/usr/local/lib/python3.10/json/decoder.py\", line 337, in decode\n    obj, end = self.raw_decode(s, idx=_w(s, 0
