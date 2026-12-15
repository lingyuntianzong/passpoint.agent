# WP1 · M02 考试资料与题库验收

`ExamPackCatalog` 提供共同契约的 `LoadExamPack`。导入阶段复用现有 PDF/TXT 提取，产出带 SHA-256、提取版本、资料单元与位置的候选。人审将明确核准的题干、选项和范围绑定到同一来源。评分草案有独立规则版本，可引用同题包内的另一项资料作为评分依据。 [实现入口](../../astrometric/exam_pack.py) · [进程内对接契约](../../docs/phase2-contracts.md)

## 运行与验证

```powershell
python -B -X utf8 -m examples.wp1.demo
python -B -X utf8 -m examples.wp1.demo --inspect examples/wp1/astronomy.txt
python -B -X utf8 -m unittest discover -s tests -p 'test_wp1*.py' -v
python -B -X utf8 -m unittest discover -s tests -p 'test_phase2_contracts.py' -v
python -B -X utf8 -m unittest discover -s tests -v
```

- 自编生态学示例以 UTF-8 LF 归档原文，提取器 `wp1-1`。7 条题目候选中有 3 道可评分题、3 道已审核题面但不可评分、1 道尚未审核的题。两个固定题包版本同时可读，`forest` 的旧规则为 1 分，新规则为 2 分。演示的答题视图只含 `id`、`prompt`、`choices`。原文 SHA-256 为 `e4f3c6276e63d6f2eab460b2fca0c505446852271c9b535c6ae78874b477325f`。 [合成原文](ecology.txt) · [样例与固定版本摘要](demo.py)
- 独立天文学样例由主协调 Agent 编写，WP1 核心冻结后才提供给实现者，使用同一提取器和默认配置。原文 LF 字节的 SHA-256 为 `80d118e62d10649e5cd07e4b126de8b03178a24b8c5cfabd02fabf882b638fdf`。第 3、7 行各提取一道 A/B/C 选择题，第 12 行提取一道开放题，3 条均未审核，已发布题目为 0。样例覆盖不同编号、题型、候选选项和行定位。 [独立合成原文](astronomy.txt) · [复现测试](../../tests/test_wp1_exam_pack.py)
- 运行环境为 Windows、Python 3.12.14 和仓库既有 PDF 依赖。模块独测 16 项、公共契约 9 项通过。完整回归 51 项通过，1 项第一阶段受限 PDF 与审核资料用例在默认独立环境跳过。合成多页 PDF 另行覆盖第 1、2 页定位、无可提取文本和损坏文件。 [模块测试](../../tests/test_wp1_exam_pack.py)

## 本地对接和维护

1. 可信宿主实例化 `ExamPackCatalog(authorize=...)`，调用 `extract(path, use=..., authorization_ref=...)`。本地授权回调按 `(许可记录引用, 原字节 SHA-256)` 判定，需来自宿主保存的真实许可记录，覆盖提取、发布及读取。自编合成材料由可信宿主标记 `synthetic`。多个资料可共享同一题包用途和许可引用，每项均独立检查 SHA-256。读取正式本地材料时保留原字节，行尾或编码变化会产生新摘要。
2. 使用 `SourceExtraction.units` 对照原文。TXT 提供 1 起始行号，PDF 提供 1 起始页码及页内提取行号。单元 ID 带资料摘要，适用于多资料范围映射。`propose_semantics` 可调用可信注入的本地替身，输入带资料摘要、内容、模型和提示词版本，输出仍需核对单元引用。自动选项和语义候选留在审核入口，候选提取结果可保留原文中的答案或批注。
3. 人审用真实审核引用填写 `QuestionReview`，明确定稿题干和选项，并确认无答案或原文批注泄漏。`Focus.unit_ids` 必须覆盖审核题的来源单元。单选精确匹配规则用 `RuleDraft`，须关联同一已审核题、来源和审核引用。缺答、缺规则或无效规则仍可保留已审核题面，规则引用为空。未审核原文仅进入候选层。错绑来源、重复出版同一明确原文重复题和规则版本冲突会拒绝发布。
4. 维护端通过 `publish` 建立不可覆盖的 `(id, version)` 版次。保留原字节、已核准的审核与草案、提取器版本和 `PackEdition.fingerprint`。进程重启后由可信宿主按已固定的发布输入重建目录，并传 `expected_fingerprint` 确认内容。原版本内容漂移会导致发布失败。变更规则内容时同时发布新的规则版本和题包版本。`PackEdition` 及 `ExamPack` 供内部授权路径使用，进入学习者输出的字段从 `visible_question` 显式投影。
5. WP2 按 `catalog(ref)` 获得固定题包并使用题目 ID 和 `Question.rule` 评分。WP3、WP4、WP5 可由宿主保存相同的 `edition(ref).focuses` 与 `PackRef`。档案访问、正式生产发题绑定及曝光状态由后续接线处理。

WP1 提供 S08 所需的题库不足及来源或规则失效边界。当前验证覆盖自编题、文本型 PDF、单选精确匹配和本地授权替身。扫描 OCR、复杂版面及多选、主观题、正式考试题源与分值口径需要单独验证。合成样例用于检验功能行为和可重放性。
