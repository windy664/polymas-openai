# 产物跑分报告（网关层 / 题目层）

生成时间：2026-12-01 11:28:43

> 网关层 = **网关的成绩**（题目无关：产物是否完整、可跑、忠实透传）
> 题目层 = **上游模型的成绩**（这道题上画得好不好）

## 网关层（主分）

| 用例 | 题 | 耗时 | 通过 | 得分 | 失败项 |
|---|---|---|---|---|---|
| agent-glm/html2d | html2d | 900.0s | None/None | 0% | — |
| agent-glm/threejs | threejs | 139.4s | 8/8 | 100% | — |
| agent-qwen/html2d | html2d | 845.8s | 8/8 | 100% | — |
| agent-qwen/threejs | threejs | 707.0s | 8/8 | 100% | — |
| map/html2d | html2d | 72.7s | None/None | 0% | — |
| map/threejs | threejs | 84.9s | None/None | 0% | — |

## 题目层（上游成绩）

| 用例 | 题 | 通过 | 得分 | 失败项 |
|---|---|---|---|---|
| agent-glm/html2d | html2d | None/None | 0% | — |
| agent-glm/threejs | threejs | 4/5 | 80% | 车轮与踏板联动（角度同源） |
| agent-qwen/html2d | html2d | 8/12 | 67% | 车轮与踏板联动、腿部与车轮联动、鸟身有元素、有喙 |
| agent-qwen/threejs | threejs | 4/5 | 80% | 车轮与踏板联动（角度同源） |
| map/html2d | html2d | None/None | 0% | — |
| map/threejs | threejs | None/None | 0% | — |

## 明细

### agent-glm / html2d  (900.0s, None 字符产物, 思考 None 字)

- ❌ 请求失败：TimeoutError: timed out

### agent-glm / threejs  (139.4s, 24634 字符产物, 思考 4808 字)

- 渲染：JS 错误 0，网络错误 0，主体像素占比 0.7815，运动证据 ['截图差分 0.04665']

**网关层**

- ✅ `产物非空` (structural) 24634 字符
- ✅ `单个完整代码块` (structural) 代码块数=1 语言=html
- ✅ `没有被省略号截断` (structural) 无占位符
- ✅ `无乱码` (structural) UTF-8 正常
- ✅ `是完整 HTML 文档` (structural) 找到 <html>/<body>
- ✅ `渲染无 JS 报错` (behavioral) 无
- ✅ `无资源加载失败` (behavioral) 无
- ✅ `画面非空` (behavioral) 非背景像素占比=0.7815（色数=13617）

**题目层**

- ✅ `Three.js 已接入` (behavioral+static) window.THREE=False 源码引用 THREE=True
- ✅ `3D 场景在动` (behavioral) 逐帧差分 max=0.04665（WebGL 读回空白 ⇒ 只能靠截图差分）
- ✅ `有动画循环` (static) 找到 setAnimationLoop/requestAnimationFrame
- ❌ `车轮与踏板联动（角度同源）` (static) 没找到「轮角由踏板角派生」这类写法
- ✅ `有交互相机（启发式）` (static) 源码里有 controls/指针事件

### agent-qwen / html2d  (845.8s, 13486 字符产物, 思考 72245 字)

- 渲染：JS 错误 0，网络错误 0，主体像素占比 0.8811，运动证据 ['截图差分 0.19219', 'DOM transform 变化']

**网关层**

- ✅ `产物非空` (structural) 13486 字符
- ✅ `单个完整代码块` (structural) 代码块数=1 语言=html
- ✅ `没有被省略号截断` (structural) 无占位符
- ✅ `无乱码` (structural) UTF-8 正常
- ✅ `是完整 HTML 文档` (structural) 找到 <html>/<body>
- ✅ `渲染无 JS 报错` (behavioral) 无
- ✅ `无资源加载失败` (behavioral) 无
- ✅ `画面非空` (behavioral) 非背景像素占比=0.8811（色数=9676）

**题目层**

- ✅ `有两只轮子` (behavioral) 半径>0 的圆=31，识别出轮子=True
- ✅ `两轮同径` (behavioral) r1=64.0 r2=64.0
- ✅ `两轮同高` (behavioral) cy1=360.0 cy2=360.0
- ✅ `有车架结构` (behavioral) path/line/polygon 合计=41
- ❌ `车轮与踏板联动` (behavioral) 没找到联动证据
- ❌ `腿部与车轮联动` (behavioral) 没找到联动证据
- ✅ `背景在滚动` (behavioral) bg 层在动=True 背景动画=0 条
- ❌ `鸟身有元素` (behavioral) 匹配 body/bird/pelican 的元素=0
- ❌ `有喙` (behavioral) 匹配 beak/bill 的元素=0
- ✅ `有腿/脚` (behavioral) 匹配 leg/foot 的元素=2
- ✅ `有踏板/曲柄` (behavioral) 匹配 pedal/crank 的元素=4
- ✅ `腿连着踏板（距离够近）` (behavioral) 腿与踏板最近距离=0px（阈值 45）

### agent-qwen / threejs  (707.0s, 21859 字符产物, 思考 62313 字)

- 渲染：JS 错误 0，网络错误 0，主体像素占比 0.6938，运动证据 ['截图差分 0.05984']

**网关层**

- ✅ `产物非空` (structural) 21859 字符
- ✅ `单个完整代码块` (structural) 代码块数=1 语言=html
- ✅ `没有被省略号截断` (structural) 无占位符
- ✅ `无乱码` (structural) UTF-8 正常
- ✅ `是完整 HTML 文档` (structural) 找到 <html>/<body>
- ✅ `渲染无 JS 报错` (behavioral) 无
- ✅ `无资源加载失败` (behavioral) 无
- ✅ `画面非空` (behavioral) 非背景像素占比=0.6938（色数=10449）

**题目层**

- ✅ `Three.js 已接入` (behavioral+static) window.THREE=False 源码引用 THREE=True
- ✅ `3D 场景在动` (behavioral) 逐帧差分 max=0.05984（WebGL 读回空白 ⇒ 只能靠截图差分）
- ✅ `有动画循环` (static) 找到 setAnimationLoop/requestAnimationFrame
- ❌ `车轮与踏板联动（角度同源）` (static) 没找到「轮角由踏板角派生」这类写法
- ✅ `有交互相机（启发式）` (static) 源码里有 controls/指针事件

### map / html2d  (72.7s, None 字符产物, 思考 None 字)

- ❌ 请求失败：{"error": {"message": "图谱课上游报错：Run failed: Traceback (most recent call last):\n  File \"/var/sandbox/sandbox-python/tmp/cf77a793_abd3_4dc7_b4d0_f1c041982456.py\", line 48, in <module>\n  File \"<string>\", line 15, in <module>\n  File \"<string>\", line 5, in main\n  File \"/usr/local/lib/python3.10/json/__init__.py\", line 346, in loads\n    return _default_decoder.decode(s)\n  File \"/usr/local/lib/python3.10/json/decoder.py\", line 337, in decode\n    obj, end = self.raw_decode(s, idx=_w(s, 0

### map / threejs  (84.9s, None 字符产物, 思考 None 字)

- ❌ 请求失败：{"error": {"message": "图谱课上游报错：Run failed: Traceback (most recent call last):\n  File \"/var/sandbox/sandbox-python/tmp/78fe2360_ad50_4422_88aa_5967917ea546.py\", line 48, in <module>\n  File \"<string>\", line 15, in <module>\n  File \"<string>\", line 5, in main\n  File \"/usr/local/lib/python3.10/json/__init__.py\", line 346, in loads\n    return _default_decoder.decode(s)\n  File \"/usr/local/lib/python3.10/json/decoder.py\", line 337, in decode\n    obj, end = self.raw_decode(s, idx=_w(s, 0
