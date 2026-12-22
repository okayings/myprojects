"""Fixed I05 prompts. Expectation labels stay outside the Agent context."""

# Texts and queries are independently phrased and split by workflow concept.
CONCEPTS = (
    ("channels", "Check channel count and sampling frequency before preparing inputs.",
     "准备输入前核对通道数和采样频率。", "Which montage and sample rate should I inspect?",
     "开始处理前如何核对导联与采样率？"),
    ("quality", "Screen recording quality for constant channels and non-finite samples.",
     "检查坏导联、恒定通道与非有限采样。", "How can we assess bad or flat channels?",
     "怎样检查信号质量和坏通道？"),
    ("window", "Use the compatible protocol to select an authorized recording window.",
     "依据兼容协议选取授权的脑电时间窗。", "What protocol defines the permitted analysis segment?",
     "怎样按协议选择分析时窗？"),
    ("evidence", "Bind the classifier prediction to the current tool artifact and evidence.",
     "将情绪模型预测与当前工具产物和证据绑定。", "How do I link the prediction to its current artifact?",
     "怎样把推理结果关联到本次产物证据？"),
)

GROUPS = ("en-en", "zh-zh", "zh-en", "wrong-scope", "lifecycle", "index-fault")

QUERY_TERMS = (
    (("采样", "导联"), "sampling frequency channel montage"),
    (("质量", "坏通道"), "recording quality bad constant channels"),
    (("协议", "时窗"), "compatible protocol analysis window"),
    (("推理", "产物", "证据"), "classifier prediction artifact evidence"),
)


def expand_query(query):
    """Append a small domain glossary to mixed-language retrieval queries."""
    terms = [english for words, english in QUERY_TERMS if any(word in query for word in words)]
    return " ".join([query, *terms])[:240]


def task_set():
    return [
        {"id": f"{group}-{key}", "group": group, "concept": index,
         "split": "dev" if index < 2 else "heldout"}
        for group in GROUPS for index, (key, *_texts) in enumerate(CONCEPTS)
    ]
