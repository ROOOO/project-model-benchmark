"""Static compact comparison views derived from sealed condition statistics."""
from __future__ import annotations

import csv
from decimal import Decimal, ROUND_HALF_UP
import html
import io
import json

from core import V3_METRICS, require, three_dimension_scoring
from billing import SUBSCRIPTION_LABEL, format_usd


DIMENSIONS = (("accuracy", "准确"), ("coverage", "覆盖"),
              ("insight", "洞察"), ("readability", "表达"))


def dimensions(topic):
    return tuple((k, label) for k, label in DIMENSIONS if not three_dimension_scoring(topic) or k != "readability")
STAT_FIELDS = ("n", "mean", "median", "min", "max")
EXECUTION_LABELS = {"project-readonly": "工程只读 · 原生代理",
                    "project-full-access-cli": "工程 CLI · Full Access",
                    "project-readonly-cli": "工程 CLI · 受限", "fixed-evidence": "固定材料 · 禁工具"}


def display_topics(groups):
    """Join only display lists; condition identities and statistics stay intact."""
    topics = {}
    for group in groups:
        key = tuple(group.get(k) for k in ("case_id", "rubric_sha256", "scoring_version", "execution_mode"))
        maxima = group.get("dimension_maxima", group.get("weights", {}))
        if key not in topics:
            topics[key] = {k: group.get(k) for k in ("case_id", "title", "label", "rubric_sha256", "scoring_version", "execution_mode")}
            topics[key].update(id=f"topic-{len(topics) + 1}", dimension_maxima=maxima,
                               member_case_ids=[], conditions=[], sources=[])
        topic = topics[key]
        if group.get("review_revision"):
            topic["review_revision"] = group["review_revision"]
        require(topic["dimension_maxima"] == maxima, "Same-topic dimension maxima differ")
        topic["member_case_ids"].append(group["id"])
        topic["conditions"].extend(group.get("conditions", []))
        known = {s["id"] for s in topic["sources"]}
        topic["sources"].extend(s for s in group.get("sources", []) if s["id"] not in known)
    return list(topics.values())


def _metrics(topic):
    if topic["execution_mode"] == "project-readonly":
        return (("answer_ready_s", "答案交付（秒）", "median", 1),
                ("workflow_elapsed_s", "全部任务结束（秒）", "median", 1)), "tree_"
    return (("elapsed_s", "完成（秒）", "median", 1),), ""


def _fields(topic):
    times, prefix = _metrics(topic)
    return ["quality", *(k for k, _ in dimensions(topic)), *(k for k, *_ in times),
            prefix + "input_tokens", prefix + "output_tokens", prefix + "estimated_api_usd", "estimated_subscription_credits", "estimated_subscription_usd",
            *([*V3_METRICS, "previous_quality", "quality_delta"] if topic.get("scoring_version") in (3, 4) else []),
            *(["pre_review_quality", "review_quality_delta"] if topic.get("review_revision") else [])]


def _ordered(conditions):
    order = {"low": 0, "medium": 1, "high": 2, "xhigh": 3, "max": 4, "ultra": 5}
    return sorted(conditions, key=lambda c: (order.get(c["effort"], 99), c["effort"],
                  c.get("service_tier", "default") != "default", c["model"],
                  c.get("batch", ""), c["id"]))


def compact_data(data, source_sha256, cli_versions=None):
    cli_versions = cli_versions or {}
    sources = {(s["case"], s["origin_batch_id"]): s for s in data["source_batches"]}
    require(len(sources) == len(data["source_batches"]), "Duplicate compact source identity")
    result = {"schema_version": 1, "generated_at": data.get("generated_at"),
              "source": "comparison-data.json", "source_sha256": source_sha256,
              "topics": [], "rows": [], "billing_context": data.get("billing_context")}
    seen = set()
    for topic in display_topics(data["cases"]):
        result["topics"].append({k: v for k, v in topic.items() if k != "conditions"})
        for c in _ordered(topic["conditions"]):
            require(c["id"] not in seen, "Duplicate compact condition identity")
            seen.add(c["id"])
            src = sources[(c["case"], c["origin_batch_id"])]
            require(src["execution_profile_id"] == c["execution_profile_id"], "Compact source profile mismatch")
            row = {"topic_id": topic["id"], "case_id": topic["case_id"],
                   "case_title": topic.get("title") or topic.get("label"), "condition_id": c["id"],
                   "case": c["case"], "rubric_sha256": topic["rubric_sha256"],
                   "scoring_version": topic["scoring_version"], "execution_mode": c["execution_mode"],
                   "execution_profile_id": c["execution_profile_id"], "source_id": src["id"],
                   "source_batch": src["batch"], "origin_batch_id": c["origin_batch_id"],
                   "price_as_of": src.get("price_as_of"), "cli_version": cli_versions.get(src["id"]),
                    "billing_basis": "included_subscription_estimate", "billing_unit": "USD",
                    "billing_rules_as_of": data.get("billing_context", {}).get("as_of"),
                   "model": c["model"], "effort": c["effort"],
                   "service_tier": c.get("service_tier", "default"),
                   "speed": c.get("speed_mode") or ("Fast" if c.get("service_tier") == "priority" else "Standard"),
                   "valid_n": c["valid_completed"], "planned_n": c["planned"],
                   "critical_errors": c.get("critical_errors"), "error_answers": c.get("error_answers")}
            if topic.get("scoring_version") in (3, 4):
                row.update(critical_omissions=c.get("critical_omissions"), omission_answers=c.get("omission_answers"),
                           critical_error_answers=c.get("critical_error_answers"), critical_omission_answers=c.get("critical_omission_answers"))
            if "previous_scoring_version" in c:
                row["previous_scoring_version"] = c["previous_scoring_version"]
            if c.get("review_revision"):
                row["review_revision"] = c["review_revision"]
            for key, _ in dimensions(topic):
                row[key + "_maximum"] = topic["dimension_maxima"].get(key)
            for key in _fields(topic):
                stat = c["statistics"].get(key, {})
                for field in STAT_FIELDS:
                    row[key + "_" + field] = stat.get(field, 0 if field == "n" else None)
            result["rows"].append(row)
    result.update(topic_count=len(result["topics"]), condition_count=len(result["rows"]), additional_model_calls=0)
    return result


def _number(value, places=1, comma=False):
    if value is None:
        return "—"
    rounded = Decimal(str(value)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    return format(rounded, f",.{places}f" if comma else f".{places}f")


def _coverage(row, metric):
    n = row.get(metric + "_n", 0)
    return f" [{n}/{row['valid_n']}]" if n != row["valid_n"] else ""


def compact_cells(row, topic):
    times, prefix = _metrics(topic)
    def metric(key, center="mean", places=1, comma=False):
        return _number(row.get(key + "_" + center), places, comma) + _coverage(row, key)
    quality = metric("quality")
    if row.get("quality_mean") is not None:
        quality = (f"{_number(row['quality_mean'])} [{_number(row['quality_min'])}–{_number(row['quality_max'])}]"
                   + _coverage(row, "quality"))
    return [row["effort"], row["speed"], row["model"], row.get("cli_version") or "—",
            f"{row['valid_n']}/{row['planned_n']}", quality,
            " / ".join(metric(k) for k, _ in dimensions(topic)),
            " / ".join(_number(row.get(k), 0) for k in ("critical_errors", "error_answers")),
            *(metric(k, center, places) for k, _, center, places in times),
            " / ".join(metric(prefix + k, places=0, comma=True) for k in ("input_tokens", "output_tokens")),
            format_usd(row.get("estimated_subscription_usd_mean")) + _coverage(row, "estimated_subscription_usd")]


def render_compact(compact, data):
    esc = lambda v: html.escape(str(v), quote=True)
    has_matrix = bool(compact["topics"]) and all(t["scoring_version"] in (3, 4) for t in compact["topics"])
    report_links = ('<a href="report.html">矩阵主报告</a><a href="detail.html">完整性能与图表</a>'
                    if has_matrix else '<a href="report.html">完整综合报告</a>')
    parts = ['''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>模型紧凑对照</title>
<style>body{font:15px/1.55 system-ui,"Segoe UI",sans-serif;color:#17243b;background:#f4f7fb;margin:0}main{max-width:1800px;margin:auto;padding:28px}h1{font-size:30px;margin:0 0 12px}h2{margin:30px 0 8px;font-size:21px}.note{background:#e8f1ff;border-left:4px solid #2966d3;padding:12px 16px}.scroll{overflow:auto;background:white;border:1px solid #dce5f0;border-radius:8px}table{border-collapse:collapse;width:100%;white-space:nowrap;font-variant-numeric:tabular-nums}th,td{padding:8px 10px;border-bottom:1px solid #e4eaf3;text-align:right}th{background:#eaf0f8}th:nth-child(-n+4),td:nth-child(-n+4){text-align:left}small,details{color:#53657b}.links a{display:inline-block;margin-right:16px}details{font-size:13px;margin-top:8px;overflow-wrap:anywhere}@media(max-width:700px){main{padding:16px}h1{font-size:24px}}</style></head><body><main><h1>模型紧凑对照</h1>
<p>按题目、评分细则和执行模式并列各批配置，每行保留原统计，不合并跨批样本。</p>
<p class="links"><a href="question-overview.html">跨执行模式逐题对照</a>''' + report_links + '''<a href="compact.csv">下载本表 CSV</a><a href="compact-data.json">下载本表 JSON</a><a href="comparison.zip">完整结果包</a></p>''']
    limits = list(dict.fromkeys([*(data.get("limitations") or []), *(data.get("assessment", {}).get("limitations") or [])]))
    parts.append('<div class="note">' + ''.join(f'<p>{esc(x)}</p>' for x in limits) + '</div>')
    billing = data.get("billing_context") or {}
    parts.append('<p class="note">' + SUBSCRIPTION_LABEL + '展示均值；Standard 1×，Fast 2.5×。规则核对日期 ' + esc(billing.get("as_of") or "未知") + '。' + esc(billing.get("note") or "美元等值估算未知；不回退 API 美元。") + '</p>')
    parts.append('<p><small>n 为有效／计划样本。指标覆盖完整时只显示一次 n；覆盖不足时在该值后标注 [已知数/有效数]，缺失显示“—”。质量为均值和范围；按冻结细则列出计分维度及各项满分，旧评分缺少的维度保持未知。耗时展示中位数：Codex 工程模式从请求发出分别计答案交付和全部任务结束；CLI 从进程启动到退出计完成耗时，包含启动开销。用量为均值，Codex 工程模式使用全树计数，CLI 使用原生累计计数，未核验完整任务树。未知模型的费用不套用 Codex 权重。API 历史费用仅保留在下载数据中。</small></p>')
    for topic in compact["topics"]:
        times, prefix = _metrics(topic)
        rows = [r for r in compact["rows"] if r["topic_id"] == topic["id"]]
        dimension_text = " / ".join(f"{label}（{_number(topic['dimension_maxima'].get(k), 0)}）" for k, label in dimensions(topic))
        headers = ["档位", "速度", "模型", "CLI", "n", "质量均值 [范围]", dimension_text,
                   "关键错误 / 错误答案", *(label for _, label, *_ in times),
                   ("全树输入 / 输出 token" if prefix else "输入 / 输出 token"), SUBSCRIPTION_LABEL]
        title = topic.get("title") or topic.get("label") or topic["case_id"]
        mode = EXECUTION_LABELS.get(topic["execution_mode"], "未知执行模式")
        parts.append(f'<section><h2>{esc(title)}</h2><p><small>评分 V{esc(topic["scoring_version"])} · {esc(mode)} · rubric {esc(topic["rubric_sha256"][:12])} · {len(rows)} 个配置。环境差异见完整报告。</small></p><div class="scroll" tabindex="0" role="region" aria-label="{esc(title)}对照表"><table><thead><tr>')
        parts.extend(f'<th scope="col">{esc(h)}</th>' for h in headers)
        parts.append('</tr></thead><tbody>')
        for row in rows:
            provenance = f"{row['source_batch']} · {row['source_id']} · {row['execution_profile_id']}"
            parts.append(f'<tr data-condition="{esc(row["condition_id"])}" title="{esc(provenance)}">')
            parts.extend(f'<td>{esc(value)}</td>' for value in compact_cells(row, topic))
            parts.append('</tr>')
        parts.append('</tbody></table></div><details><summary>来源与运行环境</summary><ul>')
        for source in topic["sources"]:
            parts.append(f'<li><a href="sources/{esc(source["id"])}/summary.json">{esc(source["batch"])}</a> · {esc(source["execution_profile_id"])} · 价格日期 {esc(source.get("price_as_of") or "未知")}</li>')
        parts.append('</ul></details></section>')
    parts.append('<footer><p><small>本表与完整报告共用封存统计，无新增模型调用；完整来源、答案和逐项评分见完整报告与数据文件。</small></p></footer></main></body></html>')
    return ''.join(parts)


def question_overview_artifacts(compact, data):
    """Place modes side by side without merging samples or their statistics."""
    topics, rows = {}, []
    for row in compact["rows"]:
        key = tuple(row[k] for k in ("case_id", "rubric_sha256", "scoring_version"))
        if key not in topics:
            topics[key] = {"id": f"question-{len(topics) + 1}", "case_id": row["case_id"],
                           "title": row["case_title"], "rubric_sha256": row["rubric_sha256"],
                           "scoring_version": row["scoring_version"],
                           "dimension_maxima": next(t["dimension_maxima"] for t in compact["topics"] if t["id"] == row["topic_id"])}
        native = row["execution_mode"] == "project-readonly"
        delivery = "answer_ready_s" if native else "elapsed_s"
        prefix = "tree_" if native else ""
        value = {**row, "question_id": topics[key]["id"],
                 "execution_label": EXECUTION_LABELS.get(row["execution_mode"], "未知执行模式"),
                 "delivery_metric": delivery,
                 "token_basis": "Codex 全树" if native else "CLI 原生累计" if row["execution_mode"].endswith("-cli") else "固定材料单线程"}
        for target, source in (("delivery_s", delivery), ("workflow_s", "workflow_elapsed_s"),
                               ("observed_input_tokens", prefix + "input_tokens"),
                               ("observed_output_tokens", prefix + "output_tokens")):
            for field in STAT_FIELDS:
                value[target + "_" + field] = row.get(source + "_" + field, 0 if field == "n" else None)
        rows.append(value)
    payload = {"schema_version": 1, "source": "comparison-data.json",
               "source_sha256": compact["source_sha256"], "topics": list(topics.values()),
               "rows": rows, "statistics_merged": False, "additional_model_calls": 0}
    esc = lambda v: html.escape(str(v), quote=True)
    has_matrix = bool(topics) and all(t["scoring_version"] in (3, 4) for t in topics.values())
    overview_report_links = ('<a href="report.html">矩阵主报告</a> · <a href="detail.html">完整性能与图表</a>'
                             if has_matrix else '<a href="report.html">完整报告与原文</a>')
    parts = ['''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>逐题模型对照</title><style>
body{margin:0;background:#f4f7fb;color:#17243b;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif}main{max-width:1800px;margin:auto;padding:26px}h1{margin:0}h2{font-size:22px;margin-top:32px}.note{padding:14px 18px;background:#e8f1ff;border-left:4px solid #2966d3}.scroll{overflow:auto;background:white;border:1px solid #dce5f0}table{border-collapse:collapse;width:100%;white-space:nowrap;font-variant-numeric:tabular-nums}th,td{padding:9px 11px;border-bottom:1px solid #dce5f0;text-align:right}th{background:#eaf0f8}th:nth-child(-n+3),td:nth-child(-n+3){text-align:left}small{color:#53657b}a{color:#175dbc}.current{background:#eef8f3}@media(max-width:700px){main{padding:14px}h1{font-size:25px}}</style></head><body><main><h1>逐题模型对照</h1>
<p>''' + overview_report_links + ''' · <a href="compact.html">按执行模式分表</a> · <a href="question-overview.csv">CSV</a> · <a href="question-overview.json">JSON</a> · <a href="comparison.zip">结果包</a></p>''']
    assessment = data.get("assessment") or {}
    parts.append('<div class="note"><p>' + esc(assessment.get("conclusion") or "各行保留独立来源与原统计。") + '</p>')
    for text in [*(assessment.get("evidence") or []), *(data.get("limitations") or []), *(assessment.get("limitations") or [])]:
        parts.append('<p>' + esc(text) + '</p>')
    parts.append('</div><p><small>质量为均值 [范围]。正式V3计准确 / 覆盖 / 洞察（70 / 20 / 10），表达不计分；历史V2计准确 / 覆盖 / 洞察 / 表达（50 / 20 / 10 / 20）。耗时为中位数：Codex 从请求发出计答案交付及全树结束，CLI 从进程启动至退出，含启动开销；两者不可作为相同计时口径排名。用量为均值，各行单列计数范围，原生计数语义可能不同。缺失为 —；覆盖不足显示 [已知/有效]。费用仅对有可靠规则和完整用量的模型估算，不代表现金扣费。各行统计独立，未合并跨模式样本。</small></p>')
    headers = ["模型 / 档位", "执行条件", "用量范围", "n", "质量均值 [范围]", "准确 / 覆盖 / 洞察 / 表达",
               "关键错误 / 错误答案", "交付／CLI完成（秒）", "全树结束（秒）", "输入 / 输出 token", SUBSCRIPTION_LABEL]
    for topic in topics.values():
        topic_headers = [h.replace("准确 / 覆盖 / 洞察 / 表达", "准确 / 覆盖 / 洞察") if three_dimension_scoring(topic) else h for h in headers]
        parts.append(f'<section><h2>{esc(topic["title"])}</h2><p><small>评分 V{esc(topic["scoring_version"])} · rubric {esc(topic["rubric_sha256"][:12])}</small></p><div class="scroll"><table><thead><tr>')
        parts.extend('<th>' + esc(h) + '</th>' for h in topic_headers)
        parts.append('</tr></thead><tbody>')
        for row in (r for r in rows if r["question_id"] == topic["id"]):
            def metric(k, center="mean", places=1):
                return _number(row.get(k + "_" + center), places, places == 0) + _coverage(row, k)
            quality = f'{metric("quality")} [{_number(row["quality_min"])}–{_number(row["quality_max"])}]'
            cells = [f'{row["model"]} / {row["effort"]}', row["execution_label"], row["token_basis"],
                     f'{row["valid_n"]}/{row["planned_n"]}', quality,
                     " / ".join(metric(k) for k, _ in dimensions(topic)),
                     " / ".join(_number(row.get(k), 0) for k in ("critical_errors", "error_answers")),
                     metric("delivery_s", "median"), metric("workflow_s", "median"),
                     " / ".join(metric("observed_" + k, places=0) for k in ("input_tokens", "output_tokens")),
                     format_usd(row.get("estimated_subscription_usd_mean")) + _coverage(row, "estimated_subscription_usd")]
            css = ' class="current"' if row["execution_mode"] == "project-full-access-cli" else ""
            parts.append(f'<tr{css} data-condition="{esc(row["condition_id"])}" title="{esc(row["source_batch"])} · {esc(row["execution_profile_id"])}">')
            parts.extend('<td>' + esc(c) + '</td>' for c in cells)
            parts.append('</tr>')
        parts.append('</tbody></table></div></section>')
    parts.append('</main></body></html>')
    fields = list(dict.fromkeys(k for row in rows for k in row))
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return {"question-overview.html": ''.join(parts), "question-overview.csv": stream.getvalue(),
            "question-overview.json": json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"}


def compact_artifacts(data, source_sha256, cli_versions=None):
    compact = compact_data(data, source_sha256, cli_versions)
    fields = list(dict.fromkeys(k for r in compact["rows"] for k in r))
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(compact["rows"])
    overview = question_overview_artifacts(compact, data)
    result = {"compact.html": render_compact(compact, data), "compact.csv": stream.getvalue(),
              "compact-data.json": json.dumps(compact, ensure_ascii=False, indent=2, allow_nan=False) + "\n", **overview}
    if compact["topics"] and all(t["scoring_version"] in (3, 4) for t in compact["topics"]):
        result["matrix.html"] = render_principle_matrix(json.loads(overview["question-overview.json"]), data)
    return result


MODEL_SHORT_NAMES = {
    "gpt-6.3-astra": "6.3 Astra",
    "gpt-6.2-sol": "6.2 Sol",
    "gpt-6.2-astra": "6.2 Astra",
    "gpt-6.1-sol": "旧 6.1 Sol",
    "gpt-6-astra": "旧 6 Astra",
    "gpt-6.1-terra": "旧 6.1 Terra",
    "gemini-4-neon-xhigh": "Neon Extra",
    "claude-opus-5-5-high": "Opus 5.5",
    "claude-sonnet-5-5-high": "Sonnet 5.5",
}


def _short_judge_label(label):
    text = (label or "").strip()
    for prefix, short in (("6.1 Sol Max", "Sol"), ("6.3 Astra Max", "6.3A"), ("6.2 Astra Max", "6.2A"),
                          ("Neon XHigh", "Neon"), ("Neon Extra High", "Neon"), ("原封存评分", "原评")):
        if text == prefix:
            return short
    parts = text.split()
    return parts[0] if len(parts) == 1 else " ".join(parts[:2])[:10]


def _dec_mean(values):
    nums = [Decimal(str(v)) for v in values if v is not None]
    return sum(nums, Decimal(0)) / len(nums) if nums else None


def _matrix_dim_list(dim_means, topic):
    scales = dimensions(topic)
    out = []
    for key, label in scales:
        maximum = topic.get("dimension_maxima", {}).get(key)
        val = dim_means.get(key)
        is_full = False
        is_drop = False
        if val is not None and maximum is not None:
            d_val = Decimal(str(val))
            d_max = Decimal(str(maximum))
            is_full = d_val >= d_max
            is_drop = key in ("accuracy", "coverage") and d_val < d_max
        out.append({
            "id": key,
            "label": label,
            "value": float(val) if val is not None else None,
            "value_text": _number(val),
            "max_text": f"/{_number(maximum, 0)}",
            "is_full": is_full,
            "is_drop": is_drop,
        })
    return out


def _matrix_dim_html(dim_items):
    if not dim_items:
        return '<div class="muted dim-mixed">维度量表不同，见各题</div>'
    esc = lambda value: html.escape(str(value), quote=True)
    parts = [f'<div class="dimension-scores" style="--dimension-count:{len(dim_items)}" aria-label="基础评分维度">']
    for item in dim_items:
        cls_list = []
        if item["id"] == "insight":
            cls_list.append("dim-insight")
        elif item.get("is_drop"):
            cls_list.append("dim-drop")
        elif item.get("is_full"):
            cls_list.append("dim-full")
        cls_attr = f' class="{" ".join(cls_list)}"' if cls_list else ""
        parts.append(
            f'<div{cls_attr} data-dimension="{esc(item["id"])}"><span class="dimension-label">{esc(item["label"])}</span>'
            f'<span class="dimension-value">{esc(item["value_text"])}</span>'
            f'<small class="dimension-maximum">{esc(item["max_text"])}</small></div>'
        )
    return "".join(parts) + "</div>"


def _matrix_status_html(err_str, om_str, has_err, has_om, has_disagree=False, spread_text=None):
    esc = lambda value: html.escape(str(value), quote=True)
    pills = []
    if has_disagree and spread_text:
        pills.append(f'<span class="st-pill st-dis">分歧 Δ{esc(spread_text)}</span>')
    if has_err:
        pills.append(f'<span class="st-pill st-err">错 {esc(err_str)}</span>')
    if has_om:
        pills.append(f'<span class="st-pill st-err">漏 {esc(om_str)}</span>')
    if not has_err and not has_om:
        pills.append('<span class="st-pill st-ok">无错漏</span>')
    return '<div class="cell-status">' + "".join(pills) + "</div>"


def _matrix_judge_strip_html(per_judge_items, partial_note=None, active_judge_id=None):
    esc = lambda value: html.escape(str(value), quote=True)
    chips = []
    for item in per_judge_items:
        cls = ["j-chip"]
        if item.get("missing"):
            cls.append("missing")
        elif active_judge_id:
            cls.append("active" if item["judge_id"] == active_judge_id else "dim")
        chips.append(
            f'<span class="{" ".join(cls)}" data-judge-chip="{esc(item["judge_id"])}">'
            f'<span class="j-name">{esc(item["short_label"])}</span>'
            f'<span class="j-val">{esc(item["quality_text"])}</span></span>'
        )
    if partial_note:
        chips.append(f'<span class="j-chip j-partial">{esc(partial_note)}</span>')
    wrap_cls = "judge-strip wrap" if len(chips) > 2 else "judge-strip"
    return f'<div class="{wrap_cls}">' + "".join(chips) + "</div>"


def _matrix_score_stack_html(dim_items, per_judge_items=None, partial_note=None, active_judge_id=None):
    has_judges = bool(per_judge_items)
    strip = _matrix_judge_strip_html(per_judge_items, partial_note, active_judge_id) if has_judges else ""
    cls = "score-stack with-judges" if has_judges else "score-stack"
    return f'<div class="{cls}">{strip}{_matrix_dim_html(dim_items)}</div>'


def _build_matrix_payload(overview, data):
    """Build deterministic Decimal-rounded matrix data for both static first paint and offline JS."""
    from judge_panel import model_family
    version = 4 if all(t["scoring_version"] == 4 for t in overview["topics"]) else 3
    three_dimensions = all(three_dimension_scoring(t) for t in overview["topics"])
    col_key = lambda r: f"{r['model']}||{r['effort']}||{r.get('service_tier', 'default')}"
    short_topic = lambda s: next(
        (name for word, name in (("共享", "共享预载"), ("模块", "模块生命周期"), ("NewJoy", "NewJoy"), ("活动墙", "活动墙"))
         if s.startswith(word)),
        s,
    )

    conditions = {c["id"]: c for t in data["cases"] for c in t["conditions"]}
    panel = data.get("judge_panel") or {}
    judges = list(panel.get("judges") or [])
    multi_judge = len(judges) >= 2
    judge_ids = [j["id"] for j in judges]
    judges_meta = [
        {
            "id": j["id"],
            "label": j["label"],
            "short_label": _short_judge_label(j["label"]),
            "model": j.get("model", j["id"]),
            "effort": j.get("effort", ""),
            "backend": j.get("backend", ""),
            "family": j.get("family") or model_family(j.get("model", "")),
            "judged_samples": j.get("judged_samples", j.get("answers", 0)),
            "overall_mean_text": _number(j.get("overall_mean"), 2) if j.get("overall_mean") is not None else "—",
            "audit_clean": j.get("audit_clean"),
        }
        for j in judges
    ]

    columns = []
    seen_cols = set()
    for topic_case in data["cases"]:
        for c in topic_case["conditions"]:
            ck = col_key(c)
            if ck in seen_cols:
                continue
            seen_cols.add(ck)
            model, effort, tier = c["model"], c["effort"], c.get("service_tier", "default")
            mode = "Full Access" if model.startswith("gemini-") else ("Fast" if tier == "priority" else "Standard")
            fam = model_family(model)
            self_judges = [j["id"] for j in judges_meta if j["family"] == fam and fam != "unknown"]
            columns.append({
                "key": ck,
                "model": model,
                "effort": effort,
                "tier": tier,
                "label": MODEL_SHORT_NAMES.get(model, model),
                "mode_label": f"{effort} · {mode}",
                "family": fam,
                "self_judge_ids": self_judges,
            })

    topics_out = []
    cells_out = {}
    samples_out = {}
    same_scales = (
        bool(overview["topics"])
        and all(t.get("dimension_maxima", {}) == overview["topics"][0].get("dimension_maxima", {}) for t in overview["topics"])
    )

    # Track per-column raw Decimal topic means for equal-topic summary calculation
    col_topic_consensus = {col["key"]: [] for col in columns}
    col_topic_by_judge = {col["key"]: {jid: [] for jid in judge_ids} for col in columns}
    col_topic_rows = {col["key"]: [] for col in columns}
    disagreement_total = 0

    for topic in overview["topics"]:
        tid = topic["id"]
        scales = dimensions(topic)
        topics_out.append({
            "id": tid,
            "title": topic["title"],
            "short_title": short_topic(topic["title"]),
            "scoring_version": topic["scoring_version"],
            "dimension_maxima": topic.get("dimension_maxima", {}),
            "dimensions": [[k, lbl, topic.get("dimension_maxima", {}).get(k)] for k, lbl in scales],
        })
        cells_out[tid] = {}
        samples_out[tid] = {}
        row_by_col = {col_key(r): r for r in overview["rows"] if r["question_id"] == tid}

        for col in columns:
            ck = col["key"]
            r = row_by_col.get(ck)
            if r is None:
                cells_out[tid][ck] = None
                samples_out[tid][ck] = []
                continue
            col_topic_rows[ck].append(r)
            cond = conditions[r["condition_id"]]
            cond_rows = cond.get("rows", [])
            valid_n = r["valid_n"]
            delivery_min = r["delivery_s_median"] / 60 if r.get("delivery_s_median") is not None else None
            delivery_text = f"{_number(delivery_min)}min" if delivery_min is not None else "—"

            # Per-judge aggregation for this cell
            by_judge_cell = {}
            present_jids = []
            if multi_judge:
                for jmeta in judges_meta:
                    jid = jmeta["id"]
                    j_rows = [s["judge_scores"][jid] for s in cond_rows if isinstance(s.get("judge_scores"), dict) and jid in s["judge_scores"]]
                    if not j_rows:
                        by_judge_cell[jid] = None
                        continue
                    present_jids.append(jid)
                    q_mean = _dec_mean([jr.get("quality") for jr in j_rows])
                    dim_means = {k: _dec_mean([jr.get("dims", {}).get(k) for jr in j_rows]) for k, _ in scales}
                    err_ans = sum((jr.get("errors") or 0) > 0 for jr in j_rows)
                    om_ans = sum((jr.get("omissions") or 0) > 0 for jr in j_rows)
                    by_judge_cell[jid] = {
                        "quality_mean": float(q_mean) if q_mean is not None else None,
                        "quality_text": _number(q_mean, 2),
                        "dims": _matrix_dim_list(dim_means, topic),
                        "error_answers": err_ans,
                        "omission_answers": om_ans,
                        "err_text": f"{err_ans}/{len(j_rows)}",
                        "om_text": f"{om_ans}/{len(j_rows)}",
                        "has_err": err_ans > 0,
                        "has_om": om_ans > 0,
                        "valid_n": len(j_rows),
                        "badge_text": f"错 {err_ans}/{len(j_rows)} · 漏 {om_ans}/{len(j_rows)}",
                        "risk": bool(err_ans or om_ans),
                        "is_best": False,
                        "_q_dec": q_mean,
                        "_dim_decs": dim_means,
                    }
                    col_topic_by_judge[ck][jid].append(by_judge_cell[jid])

                # Consensus for this cell across participating judges
                sample_cons_qs = [s["judge_consensus"]["quality_mean"] for s in cond_rows if s.get("judge_consensus")]
                cons_q = _dec_mean(sample_cons_qs) if sample_cons_qs else Decimal(str(r["quality_mean"]))
                cons_dim_decs = {
                    k: _dec_mean([s["judge_consensus"]["dims_mean"].get(k) for s in cond_rows if s.get("judge_consensus")])
                    for k, _ in scales
                }
                err_counts = [by_judge_cell[jid]["error_answers"] for jid in present_jids]
                om_counts = [by_judge_cell[jid]["omission_answers"] for jid in present_jids]
                err_lo, err_hi = (min(err_counts), max(err_counts)) if err_counts else (r.get("error_answers", 0), r.get("error_answers", 0))
                om_lo, om_hi = (min(om_counts), max(om_counts)) if om_counts else (r.get("omission_answers", 0), r.get("omission_answers", 0))
                max_spread = max((Decimal(str(s["judge_consensus"]["quality_spread"])) for s in cond_rows if s.get("judge_consensus")), default=Decimal(0))
                disagree_n = sum(bool(s.get("judge_consensus", {}).get("high_disagreement")) for s in cond_rows)
                err_disagree_cell = err_lo != err_hi
                om_disagree_cell = om_lo != om_hi
                has_disagree = bool(disagree_n or err_disagree_cell or om_disagree_cell)
                disagreement_total += disagree_n
                err_str = f"{err_lo}/{valid_n}" if err_lo == err_hi else f"{err_lo}–{err_hi}/{valid_n}"
                om_str = f"{om_lo}/{valid_n}" if om_lo == om_hi else f"{om_lo}–{om_hi}/{valid_n}"
                badge_text = f"错 {err_str} · 漏 {om_str}"
                if has_disagree:
                    badge_text = f"分歧 Δ{_number(max_spread, 1)} · " + badge_text
                per_judge_chips = [
                    {
                        "judge_id": jm["id"],
                        "label": jm["label"],
                        "short_label": jm["short_label"],
                        "quality_text": by_judge_cell[jm["id"]]["quality_text"] if by_judge_cell[jm["id"]] is not None else "—",
                        "missing": by_judge_cell[jm["id"]] is None,
                    }
                    for jm in judges_meta
                ]
                partial_note = f"仅 {len(present_jids)}/{len(judges_meta)} 评委" if len(present_jids) < len(judges_meta) else None
                consensus_cell = {
                    "quality_mean": float(cons_q) if cons_q is not None else None,
                    "quality_text": _number(cons_q, 2),
                    "dims": _matrix_dim_list(cons_dim_decs, topic),
                    "err_text": err_str,
                    "om_text": om_str,
                    "has_err": err_hi > 0,
                    "has_om": om_hi > 0,
                    "badge_text": badge_text,
                    "risk": bool(err_hi or om_hi),
                    "has_disagreement": has_disagree,
                    "disagreement_samples": disagree_n,
                    "max_spread_text": _number(max_spread, 1),
                    "judge_count": len(present_jids),
                    "total_judges": len(judges_meta),
                    "partial_note": partial_note,
                    "per_judge": per_judge_chips,
                    "is_best": False,
                    "_q_dec": cons_q,
                    "_dim_decs": cons_dim_decs,
                }
                col_topic_consensus[ck].append(consensus_cell)
            else:
                dim_decs = {k: (Decimal(str(r[k + "_mean"])) if r.get(k + "_mean") is not None else None) for k, _ in scales}
                err_ans, om_ans = r.get("error_answers", 0), r.get("omission_answers", 0)
                consensus_cell = {
                    "quality_mean": r.get("quality_mean"),
                    "quality_text": _number(r.get("quality_mean"), 2),
                    "dims": _matrix_dim_list(dim_decs, topic),
                    "err_text": f"{err_ans}/{valid_n}",
                    "om_text": f"{om_ans}/{valid_n}",
                    "has_err": err_ans > 0,
                    "has_om": om_ans > 0,
                    "badge_text": f"错 {err_ans}/{valid_n} · 漏 {om_ans}/{valid_n}",
                    "risk": bool(err_ans or om_ans),
                    "has_disagreement": False,
                    "disagreement_samples": 0,
                    "max_spread_text": "0.0",
                    "judge_count": 1,
                    "total_judges": 1,
                    "partial_note": None,
                    "per_judge": [],
                    "is_best": False,
                    "_q_dec": Decimal(str(r["quality_mean"])) if r.get("quality_mean") is not None else None,
                    "_dim_decs": dim_decs,
                }
                col_topic_consensus[ck].append(consensus_cell)

            # Strip private Decimal helpers from JSON-serialized dict
            clean_consensus = {k: v for k, v in consensus_cell.items() if not k.startswith("_")}
            clean_by_judge = {
                jid: ({k: v for k, v in val.items() if not k.startswith("_")} if val is not None else None)
                for jid, val in by_judge_cell.items()
            }
            cells_out[tid][ck] = {
                "condition_id": r["condition_id"],
                "valid_n": valid_n,
                "delivery_text": delivery_text,
                "consensus": clean_consensus,
                "by_judge": clean_by_judge,
            }

            # Slim per-sample details for audit section (final judgment only; history kept in grading-details.json)
            sample_list = []
            for s in cond_rows:
                gd = data["grading_details"].get(s["attempt_identity"], {})
                detail = gd.get("scores", {})
                s_entry = {
                    "anonymous_id": s["anonymous_id"],
                    "slot_id": s.get("slot_id") or s["anonymous_id"],
                    "attempt_identity": s["attempt_identity"],
                    "answer_link": s["answer_link"],
                    "raw_quality_text": _number(s.get("raw_quality")),
                    "principle_penalty_text": _number(s.get("principle_penalty")),
                    "quality_cap_text": _number(s.get("quality_cap")),
                    "quality_text": _number(s.get("quality")),
                    "rates_text": f'{s["weighted_error_rate"]:.1%} / {s["weighted_omission_rate"]:.1%}',
                    "consensus": s.get("judge_consensus"),
                    "audit": {
                        "points": detail.get("points", {}),
                        "notes": detail.get("notes", {}),
                        "principle_groups": s.get("principle_groups", []),
                        "checks": detail.get("checks", {}),
                        **({"presentation_notes": detail.get("presentation_notes", [])} if three_dimension_scoring(topic) else {}),
                        **({"review_notes": detail.get("review_notes", [])} if detail.get("review_notes") else {}),
                    },
                    "issues": detail.get("issues", []),
                    "by_judge": {},
                }
                if multi_judge:
                    jdetails = gd.get("judge_scores") or {}
                    for jid in judge_ids:
                        jd = jdetails.get(jid)
                        if jd is None:
                            s_entry["by_judge"][jid] = None
                            continue
                        st = jd.get("stats", {})
                        s_entry["by_judge"][jid] = {
                            "anonymous_id": jd.get("anonymous_label") or s["anonymous_id"],
                            "raw_quality_text": _number(st.get("raw_quality")),
                            "principle_penalty_text": _number(st.get("principle_penalty")),
                            "quality_cap_text": _number(st.get("quality_cap")),
                            "quality_text": _number(st.get("quality")),
                            "rates_text": f'{st.get("weighted_error_rate", 0.0):.1%} / {st.get("weighted_omission_rate", 0.0):.1%}',
                            "dims": jd.get("dims", {}),
                            "points": jd.get("points", {}),
                            "notes": jd.get("notes", {}),
                            "issues": jd.get("issues", []),
                            "presentation_notes": jd.get("presentation_notes", []),
                            "review_notes": jd.get("review_notes", []),
                        }
                sample_list.append(s_entry)
            samples_out[tid][ck] = sample_list

    # Equal-topic summary row per column & column-level coverage notes
    summary_out = {}
    summary_cons_decs = {}
    summary_judge_decs = {jid: {} for jid in judge_ids}
    n_topics = len(overview["topics"])
    for col in columns:
        ck = col["key"]
        active_jids = {jid for jid, jcells in col_topic_by_judge[ck].items() if jcells}
        col["self_judge_ids"] = [jid for jid in col["self_judge_ids"] if jid in active_jids]
        rs = col_topic_rows[ck]
        cons_cells = col_topic_consensus[ck]

        # Promote uniform partial coverage to column header so cells do not repeat yellow badges
        col_coverage_note = None
        if multi_judge and cons_cells:
            counts_set = {c["judge_count"] for c in cons_cells}
            if len(counts_set) == 1:
                only_count = next(iter(counts_set))
                if only_count < len(judges_meta):
                    col_coverage_note = f"仅 {only_count}/{len(judges_meta)} 评委"
                    for topic in overview["topics"]:
                        cobj = cells_out[topic["id"]].get(ck)
                        if cobj is not None:
                            cobj["consensus"]["partial_note"] = None
        col["coverage_note"] = col_coverage_note

        complete = len(rs) == n_topics and all(r["quality_mean"] is not None and r["delivery_s_median"] is not None for r in rs)
        delivery_mean = (sum(r["delivery_s_median"] for r in rs) / len(rs) / 60) if complete else None
        delivery_text = f"{delivery_mean:.1f}min" if delivery_mean is not None else "—"

        if complete:
            cons_q_mean = _dec_mean([c["_q_dec"] for c in cons_cells])
            summary_cons_decs[ck] = cons_q_mean
            cons_dims = (
                _matrix_dim_list({k: _dec_mean([c["_dim_decs"].get(k) for c in cons_cells]) for k, _ in dimensions(overview["topics"][0])},
                                 overview["topics"][0])
                if same_scales else []
            )
            by_judge_sum = {}
            sum_chips = []
            present_sum_count = 0
            for jmeta in judges_meta:
                jid = jmeta["id"]
                jcells = col_topic_by_judge[ck][jid]
                if len(jcells) == n_topics and all(c["_q_dec"] is not None for c in jcells):
                    jq = _dec_mean([c["_q_dec"] for c in jcells])
                    summary_judge_decs[jid][ck] = jq
                    present_sum_count += 1
                    jdims = (
                        _matrix_dim_list({k: _dec_mean([c["_dim_decs"].get(k) for c in jcells]) for k, _ in dimensions(overview["topics"][0])},
                                         overview["topics"][0])
                        if same_scales else []
                    )
                    by_judge_sum[jid] = {
                        "complete": True,
                        "quality_text": _number(jq, 2),
                        "dims": jdims,
                        "is_best": False,
                    }
                    sum_chips.append({"judge_id": jid, "short_label": jmeta["short_label"], "quality_text": _number(jq, 2), "missing": False})
                else:
                    by_judge_sum[jid] = {"complete": False, "quality_text": "—", "dims": [], "is_best": False}
                    sum_chips.append({"judge_id": jid, "short_label": jmeta["short_label"], "quality_text": "—", "missing": True})
            partial_sum_note = (
                f"仅 {present_sum_count}/{len(judges_meta)} 评委"
                if (multi_judge and present_sum_count < len(judges_meta) and not col_coverage_note) else None
            )
            summary_out[ck] = {
                "complete": True,
                "delivery_text": delivery_text,
                "consensus": {
                    "quality_text": _number(cons_q_mean, 2),
                    "dims": cons_dims,
                    "per_judge": sum_chips,
                    "partial_note": partial_sum_note,
                    "is_best": False,
                },
                "by_judge": by_judge_sum,
            }
        else:
            summary_out[ck] = {"complete": False, "delivery_text": "—", "consensus": None, "by_judge": {}}

    # Mark row-best scores per topic and on equal-topic summary (only when >= 2 columns compete)
    for topic in overview["topics"]:
        tid = topic["id"]
        cons_vals = [
            (ck, Decimal(str(cell["consensus"]["quality_mean"])))
            for ck, cell in cells_out[tid].items()
            if cell is not None and cell["consensus"].get("quality_mean") is not None
        ]
        if len(cons_vals) >= 2:
            best_q = max(v for _, v in cons_vals)
            for ck, v in cons_vals:
                if v == best_q:
                    cells_out[tid][ck]["consensus"]["is_best"] = True
        if multi_judge:
            for jid in judge_ids:
                jvals = [
                    (ck, Decimal(str(cell["by_judge"][jid]["quality_mean"])))
                    for ck, cell in cells_out[tid].items()
                    if cell is not None and cell["by_judge"].get(jid) is not None
                    and cell["by_judge"][jid].get("quality_mean") is not None
                ]
                if len(jvals) >= 2:
                    best_jq = max(v for _, v in jvals)
                    for ck, v in jvals:
                        if v == best_jq:
                            cells_out[tid][ck]["by_judge"][jid]["is_best"] = True

    if len(summary_cons_decs) >= 2:
        best_sum = max(summary_cons_decs.values())
        for ck, v in summary_cons_decs.items():
            if v == best_sum:
                summary_out[ck]["consensus"]["is_best"] = True
    if multi_judge:
        for jid in judge_ids:
            if len(summary_judge_decs[jid]) >= 2:
                best_jsum = max(summary_judge_decs[jid].values())
                for ck, v in summary_judge_decs[jid].items():
                    if v == best_jsum:
                        summary_out[ck]["by_judge"][jid]["is_best"] = True

    return {
        "schema_version": 2,
        "version": version,
        "three_dimensions": three_dimensions,
        "multi_judge": multi_judge,
        "default_judge": "consensus" if multi_judge else (judges_meta[0]["id"] if judges_meta else "primary"),
        "judges": judges_meta,
        "pairwise_offsets": panel.get("pairwise_offsets") or [],
        "high_disagreement_count": len(panel.get("high_disagreement_samples") or []) if panel else disagreement_total,
        "disagreement_threshold": panel.get("disagreement_spread_threshold", 3.0),
        "columns": columns,
        "topics": topics_out,
        "cells": cells_out,
        "summary": summary_out,
        "samples": samples_out,
    }


def _render_static_matrix_body(mdata):
    esc = lambda v: html.escape(str(v), quote=True)
    multi = mdata["multi_judge"]
    parts = []
    for topic in mdata["topics"]:
        tid = topic["id"]
        parts.append(f'<tr data-question="{esc(tid)}"><th>{esc(topic["short_title"])}</th>')
        for col in mdata["columns"]:
            cell = mdata["cells"][tid].get(col["key"])
            if cell is None:
                parts.append('<td class="empty-cell">—</td>')
                continue
            cons = cell["consensus"]
            classes = []
            if cons["risk"]:
                classes.append("risk")
            if cons["has_disagreement"]:
                classes.append("disagree")
            cls_attr = f' class="{" ".join(classes)}"' if classes else ""
            score_cls = "score best" if cons.get("is_best") else "score"
            status_html = _matrix_status_html(
                cons["err_text"], cons["om_text"], cons["has_err"], cons["has_om"],
                cons["has_disagreement"], cons.get("max_spread_text"),
            )
            stack = _matrix_score_stack_html(
                cons["dims"],
                cons["per_judge"] if multi else None,
                cons.get("partial_note") if multi else None,
            )
            parts.append(
                f'<td{cls_attr} data-condition="{esc(cell["condition_id"])}">'
                f'<div class="cell-top"><span class="{score_cls}">{esc(cons["quality_text"])}</span>'
                f'<span class="time">{esc(cell["delivery_text"])}</span></div>'
                f'{status_html}{stack}</td>'
            )
        parts.append("</tr>")
    parts.append('<tr class="summary" data-summary="mean"><th>四题等权均值</th>')
    for col in mdata["columns"]:
        s = mdata["summary"].get(col["key"])
        if not s or not s["complete"]:
            parts.append("<td>—</td>")
            continue
        cons = s["consensus"]
        score_cls = "score best" if cons.get("is_best") else "score"
        stack = _matrix_score_stack_html(
            cons["dims"],
            cons["per_judge"] if multi else None,
            cons.get("partial_note") if multi else None,
        )
        parts.append(
            f'<td><div class="cell-top"><span class="{score_cls}">{esc(cons["quality_text"])}</span>'
            f'<span class="time">{esc(s["delivery_text"])}</span></div>'
            f'{stack}</td>'
        )
    parts.append("</tr>")
    return "".join(parts)


def _render_static_audit_section(mdata):
    esc = lambda v: html.escape(str(v), quote=True)
    multi = mdata["multi_judge"]
    judges = mdata["judges"]
    parts = []
    for topic in mdata["topics"]:
        tid = topic["id"]
        parts.append(f'<details data-audit-topic="{esc(tid)}"><summary>{esc(topic["short_title"])}：逐份基础分、扣分、封顶和证据</summary>')
        for col in mdata["columns"]:
            cell = mdata["cells"][tid].get(col["key"])
            slist = mdata["samples"][tid].get(col["key"]) or []
            if not cell or not slist:
                continue
            parts.append(f'<details><summary>{esc(col["label"])}</summary>')
            if multi:
                jcols = "".join(f"<th>{esc(j['short_label'])}</th>" for j in judges)
                parts.append(f'<div class="scroll"><table class="audit"><thead><tr><th>样本</th><th>综合均分</th><th>分差</th>{jcols}<th>分歧状态</th></tr></thead><tbody>')
                for s in slist:
                    cons = s.get("consensus") or {}
                    q_txt = _number(cons.get("quality_mean"), 2) if cons.get("quality_mean") is not None else s["quality_text"]
                    sp_txt = _number(cons.get("quality_spread"), 2) if cons.get("quality_spread") is not None else "0.00"
                    flag = "高分歧" if cons.get("high_disagreement") else "一致"
                    jtds = "".join(
                        f'<td>{esc(s["by_judge"][j["id"]]["quality_text"]) if s["by_judge"].get(j["id"]) else "—"}</td>'
                        for j in judges
                    )
                    parts.append(f'<tr><td>{esc(s["slot_id"])}</td><td><strong>{esc(q_txt)}</strong></td><td>{esc(sp_txt)}</td>{jtds}<td>{esc(flag)}</td></tr>')
                parts.append("</tbody></table></div>")
                for s in slist:
                    parts.append(f'<details><summary>{esc(s["slot_id"])} · 多评委并排对照</summary><p><a href="{esc(s["answer_link"])}">原始答案</a></p>')
                    parts.append('<div class="scroll"><table class="audit"><thead><tr><th>评委</th><th>基础分</th><th>原则扣分</th><th>上限</th><th>最终分</th><th>准确/覆盖/洞察</th><th>错漏率</th></tr></thead><tbody>')
                    for j in judges:
                        jd = s["by_judge"].get(j["id"])
                        if not jd:
                            parts.append(f'<tr><td>{esc(j["label"])}</td><td colspan="6" class="muted">未评</td></tr>')
                            continue
                        dms = jd.get("dims") or {}
                        dim_str = f'{_number(dms.get("accuracy"))} / {_number(dms.get("coverage"))} / {_number(dms.get("insight"))}'
                        parts.append(f'<tr><td>{esc(j["label"])}</td><td>{esc(jd["raw_quality_text"])}</td><td>{esc(jd["principle_penalty_text"])}</td><td>{esc(jd["quality_cap_text"])}</td><td><strong>{esc(jd["quality_text"])}</strong></td><td>{esc(dim_str)}</td><td>{esc(jd["rates_text"])}</td></tr>')
                    parts.append("</tbody></table></div>")
                    for j in judges:
                        jd = s["by_judge"].get(j["id"])
                        if not jd:
                            continue
                        for issue in jd.get("issues", []):
                            parts.append(f'<p>[{esc(j["short_label"])}] ' + esc(f'{issue["kind"]} / {issue["impact_level"]} / {issue["group_id"]}：{issue["note"]}；正确依据：{issue["reference"]}；影响：{issue["impact"]}') + "</p>")
                            if issue.get("quote"):
                                parts.append("<blockquote>" + esc(issue["quote"]) + "</blockquote>")
                    parts.append("</details>")
            else:
                parts.append('<div class="scroll"><table class="audit"><thead><tr><th>样本</th><th>基础分</th><th>原则扣分</th><th>上限</th><th>最终分</th><th>错误率 / 遗漏率（辅助）</th></tr></thead><tbody>')
                for s in slist:
                    parts.append(
                        f'<tr><td>{esc(s["anonymous_id"])}</td>'
                        f'<td>{esc(s["raw_quality_text"])}</td><td>{esc(s["principle_penalty_text"])}</td>'
                        f'<td>{esc(s["quality_cap_text"])}</td><td>{esc(s["quality_text"])}</td>'
                        f'<td>{esc(s["rates_text"])}</td></tr>'
                    )
                parts.append("</tbody></table></div>")
                for s in slist:
                    parts.append(f'<details><summary>{esc(s["anonymous_id"])} · 评分依据</summary><p><a href="{esc(s["answer_link"])}">原始答案</a></p>')
                    parts.append("<pre>" + esc(json.dumps(s["audit"], ensure_ascii=False, indent=2)) + "</pre>")
                    for issue in s.get("issues", []):
                        parts.append("<p>" + esc(f'{issue["kind"]} / {issue["impact_level"]} / {issue["group_id"]}：{issue["note"]}；正确依据：{issue["reference"]}；影响：{issue["impact"]}') + "</p>")
                        if issue.get("quote"):
                            parts.append("<blockquote>" + esc(issue["quote"]) + "</blockquote>")
                    parts.append("</details>")
            parts.append("</details>")
        parts.append("</details>")
    return "".join(parts)


MATRIX_INLINE_SCRIPT = r'''
'use strict';
const M = JSON.parse(document.getElementById('matrix-data').textContent);
const $ = s => document.querySelector(s);
const esc = x => String(x ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function safeURL(x){
  const s = String(x ?? '').trim(), canonical = s.replace(/[\u0000-\u0020\u007f]/g, '');
  return /^(?:https?:|file:)/i.test(canonical) || (!/^[a-z][a-z\d+.-]*:/i.test(canonical) && !canonical.startsWith('//')) ? s : '#';
}
const state = { judge: M.default_judge, disagreementOnly: false, theme: 'dark' };

function dimsHTML(dims){
  if (!dims || !dims.length) return '<div class="muted dim-mixed">维度量表不同，见各题</div>';
  return `<div class="dimension-scores" style="--dimension-count:${dims.length}" aria-label="基础评分维度">`
    + dims.map(d => {
      const cls = d.id === 'insight' ? ' class="dim-insight"' : d.is_drop ? ' class="dim-drop"' : d.is_full ? ' class="dim-full"' : '';
      return `<div${cls} data-dimension="${esc(d.id)}"><span class="dimension-label">${esc(d.label)}</span><span class="dimension-value">${esc(d.value_text)}</span><small class="dimension-maximum">${esc(d.max_text)}</small></div>`;
    }).join('')
    + '</div>';
}
function statusHTML(errText, omText, hasErr, hasOm, hasDisagree, spreadText){
  const pills = [];
  if (hasDisagree && spreadText) pills.push(`<span class="st-pill st-dis">分歧 Δ${esc(spreadText)}</span>`);
  if (hasErr) pills.push(`<span class="st-pill st-err">错 ${esc(errText)}</span>`);
  if (hasOm) pills.push(`<span class="st-pill st-err">漏 ${esc(omText)}</span>`);
  if (!hasErr && !hasOm) pills.push('<span class="st-pill st-ok">无错漏</span>');
  return `<div class="cell-status">${pills.join('')}</div>`;
}
function stripHTML(items, partialNote, activeJudgeId){
  const chips = (items || []).map(it => {
    const cls = ['j-chip'];
    if (it.missing) cls.push('missing');
    else if (activeJudgeId) cls.push(it.judge_id === activeJudgeId ? 'active' : 'dim');
    return `<span class="${cls.join(' ')}" data-judge-chip="${esc(it.judge_id)}"><span class="j-name">${esc(it.short_label)}</span><span class="j-val">${esc(it.quality_text)}</span></span>`;
  });
  if (partialNote) chips.push(`<span class="j-chip j-partial">${esc(partialNote)}</span>`);
  return `<div class="judge-strip${chips.length>2?' wrap':''}">${chips.join('')}</div>`;
}
function stackHTML(dims, perJudge, partialNote, activeJudgeId){
  const hasJudges = Boolean(perJudge && perJudge.length);
  const strip = hasJudges ? stripHTML(perJudge, partialNote, activeJudgeId) : '';
  return `<div class="score-stack${hasJudges?' with-judges':''}">${strip}${dimsHTML(dims)}</div>`;
}
function headerTags(col){
  const tags = [];
  if (M.multi_judge && col.self_judge_ids && col.self_judge_ids.length){
    if (state.judge === 'consensus') tags.push('<span class="h-tag self-tag" title="多评委中包含与该被测模型同源的评委">含同源评委</span>');
    else if (col.self_judge_ids.includes(state.judge)) tags.push('<span class="h-tag self-tag" title="当前评委与该被测模型同源">同源评委</span>');
  }
  if (M.multi_judge && state.judge === 'consensus' && col.coverage_note){
    tags.push(`<span class="h-tag cov-tag" title="该模型列由部分评委覆盖">${esc(col.coverage_note)}</span>`);
  }
  return tags.length ? `<div class="h-tags">${tags.join('')}</div>` : '';
}
function renderHeaders(){
  const head = $('#matrixHeadRow');
  if (!head) return;
  head.innerHTML = '<th>题目</th>' + M.columns.map(col =>
    `<th><div class="col-name">${esc(col.label)}</div><small class="col-mode">${esc(col.mode_label)}</small>${headerTags(col)}</th>`
  ).join('');
}
function renderControls(){
  const tabs = $('#judgeTabs');
  if (tabs && M.multi_judge){
    const items = [{id:'consensus', label:`多评委综合 (${M.judges.length})`}, ...M.judges.map(j => ({id:j.id, label:j.label}))];
    tabs.innerHTML = items.map(it =>
      `<button type="button" class="tab-btn${state.judge===it.id?' active':''}" data-judge="${esc(it.id)}" aria-pressed="${state.judge===it.id?'true':'false'}">${esc(it.label)}</button>`
    ).join('');
  }
  const dBtn = $('#disagreementOnlyBtn');
  if (dBtn){
    const active = M.multi_judge && state.judge === 'consensus';
    dBtn.hidden = !active;
    dBtn.className = 'filter-btn' + (state.disagreementOnly ? ' active' : '');
    dBtn.setAttribute('aria-pressed', state.disagreementOnly ? 'true' : 'false');
  }
  const tBtn = $('#themeToggleBtn');
  if (tBtn){
    tBtn.textContent = state.theme === 'light' ? '深色' : '浅色';
    tBtn.setAttribute('aria-pressed', state.theme === 'light' ? 'true' : 'false');
  }
}
function renderConsistency(){
  const box = $('#consistencyBanner');
  if (!box) return;
  if (!M.multi_judge){ box.hidden = true; return; }
  box.hidden = false;
  const judgeChips = M.judges.map(j => `<span class="c-item"><strong>${esc(j.label)}</strong> 均分 ${esc(j.overall_mean_text)} <span class="c-dim">(n=${esc(j.judged_samples)})</span></span>`).join('');
  const offsets = (M.pairwise_offsets || []).map(p => {
    const ja = M.judges.find(j => j.id === p.judge_a)?.short_label || p.judge_a;
    const jb = M.judges.find(j => j.id === p.judge_b)?.short_label || p.judge_b;
    const d = typeof p.mean_b_minus_a === 'number' ? (p.mean_b_minus_a > 0 ? '+' : '') + p.mean_b_minus_a.toFixed(2) : '—';
    return `<span class="c-item">尺度差 ${esc(jb)}−${esc(ja)} <strong>${esc(d)}</strong> <span class="c-dim">(重叠 ${esc(p.overlap_n)} 份, max ${esc(typeof p.max_abs_diff==='number'?p.max_abs_diff.toFixed(1):'—')})</span></span>`;
  }).join('');
  const dis = `<span class="c-item${M.high_disagreement_count?' dis':''}">高分歧（Δ≥${esc(M.disagreement_threshold)} 或错漏分歧）<strong>${esc(M.high_disagreement_count)}</strong> 份</span>`;
  box.innerHTML = `<div class="consistency-row">${judgeChips}${offsets}${dis}</div>`;
}
function renderBody(){
  const body = $('#matrixBody');
  if (!body) return;
  const rows = [];
  for (const topic of M.topics){
    const tds = M.columns.map(col => {
      const cell = M.cells[topic.id]?.[col.key];
      if (!cell) return '<td class="empty-cell">—</td>';
      if (M.multi_judge && state.judge !== 'consensus'){
        const jcell = cell.by_judge?.[state.judge];
        if (!jcell) return `<td class="unjudged" data-condition="${esc(cell.condition_id)}"><div class="cell-top"><span class="score muted">—</span></div><div class="cell-status"><span class="st-pill st-ok">未评</span></div><div class="score-stack"><small class="muted">当前评委未覆盖</small></div></td>`;
        const cls = jcell.risk ? ' class="risk"' : '';
        const sc = jcell.is_best ? 'score best' : 'score';
        const st = statusHTML(jcell.err_text, jcell.om_text, jcell.has_err, jcell.has_om, false, null);
        const stack = stackHTML(jcell.dims, cell.consensus.per_judge, cell.consensus.partial_note, state.judge);
        return `<td${cls} data-condition="${esc(cell.condition_id)}"><div class="cell-top"><span class="${sc}">${esc(jcell.quality_text)}</span><span class="time">${esc(cell.delivery_text)}</span></div>${st}${stack}</td>`;
      }
      const cons = cell.consensus;
      const classes = [];
      if (cons.risk) classes.push('risk');
      if (cons.has_disagreement) classes.push('disagree');
      const clsAttr = classes.length ? ` class="${classes.join(' ')}"` : '';
      const sc = cons.is_best ? 'score best' : 'score';
      const st = statusHTML(cons.err_text, cons.om_text, cons.has_err, cons.has_om, cons.has_disagreement, cons.max_spread_text);
      const stack = stackHTML(cons.dims, M.multi_judge ? cons.per_judge : null, M.multi_judge ? cons.partial_note : null, null);
      return `<td${clsAttr} data-condition="${esc(cell.condition_id)}"><div class="cell-top"><span class="${sc}">${esc(cons.quality_text)}</span><span class="time">${esc(cell.delivery_text)}</span></div>${st}${stack}</td>`;
    }).join('');
    rows.push(`<tr data-question="${esc(topic.id)}"><th>${esc(topic.short_title)}</th>${tds}</tr>`);
  }
  const sumTds = M.columns.map(col => {
    const s = M.summary[col.key];
    if (!s || !s.complete) return '<td>—</td>';
    if (M.multi_judge && state.judge !== 'consensus'){
      const js = s.by_judge?.[state.judge];
      if (!js || !js.complete) return '<td class="unjudged"><div class="cell-top"><span class="score muted">—</span></div><div class="score-stack"><small class="muted">未评或未覆盖全部题目</small></div></td>';
      const sc = js.is_best ? 'score best' : 'score';
      const stack = stackHTML(js.dims, s.consensus.per_judge, s.consensus.partial_note, state.judge);
      return `<td><div class="cell-top"><span class="${sc}">${esc(js.quality_text)}</span><span class="time">${esc(s.delivery_text)}</span></div>${stack}</td>`;
    }
    const cons = s.consensus;
    const sc = cons.is_best ? 'score best' : 'score';
    const stack = stackHTML(cons.dims, M.multi_judge ? cons.per_judge : null, M.multi_judge ? cons.partial_note : null, null);
    return `<td><div class="cell-top"><span class="${sc}">${esc(cons.quality_text)}</span><span class="time">${esc(s.delivery_text)}</span></div>${stack}</td>`;
  }).join('');
  rows.push(`<tr class="summary" data-summary="mean"><th>四题等权均值</th>${sumTds}</tr>`);
  body.innerHTML = rows.join('');
}
function renderAudit(){
  const host = $('#auditSection');
  if (!host) return;
  const parts = [];
  for (const topic of M.topics){
    const inner = [];
    for (const col of M.columns){
      const cell = M.cells[topic.id]?.[col.key];
      let slist = M.samples[topic.id]?.[col.key] || [];
      if (!cell || !slist.length) continue;
      if (state.disagreementOnly && M.multi_judge && state.judge === 'consensus'){
        slist = slist.filter(s => s.consensus && s.consensus.high_disagreement);
        if (!slist.length) continue;
      }
      if (M.multi_judge && state.judge === 'consensus'){
        const jheads = M.judges.map(j => `<th>${esc(j.short_label)}</th>`).join('');
        const trows = slist.map(s => {
          const c = s.consensus || {};
          const q = typeof c.quality_mean === 'number' ? c.quality_mean.toFixed(2) : s.quality_text;
          const sp = typeof c.quality_spread === 'number' ? c.quality_spread.toFixed(2) : '0.00';
          const jtds = M.judges.map(j => `<td>${esc(s.by_judge?.[j.id]?.quality_text ?? '—')}</td>`).join('');
          return `<tr${c.high_disagreement?' class="disagree"':''}><td>${esc(s.slot_id)}</td><td><strong>${esc(q)}</strong></td><td>${esc(sp)}</td>${jtds}<td>${c.high_disagreement?'<span class="st-pill st-dis">高分歧</span>':'<span class="st-pill st-ok">一致</span>'}</td></tr>`;
        }).join('');
        const cards = slist.map(s => {
          const jrows = M.judges.map(j => {
            const jd = s.by_judge?.[j.id];
            if (!jd) return `<tr><td>${esc(j.label)}</td><td colspan="6" class="muted">未评</td></tr>`;
            const dms = jd.dims || {};
            const f1 = v => typeof v === 'number' ? v.toFixed(1) : '—';
            return `<tr><td>${esc(j.label)}</td><td>${esc(jd.raw_quality_text)}</td><td>${esc(jd.principle_penalty_text)}</td><td>${esc(jd.quality_cap_text)}</td><td><strong>${esc(jd.quality_text)}</strong></td><td>${esc(f1(dms.accuracy)+' / '+f1(dms.coverage)+' / '+f1(dms.insight))}</td><td>${esc(jd.rates_text)}</td></tr>`;
          }).join('');
          const allCritIds = [...new Set(M.judges.flatMap(j => Object.keys(s.by_judge?.[j.id]?.points || {})))];
          const critDiffRows = allCritIds.map(cid => {
            const vals = M.judges.map(j => s.by_judge?.[j.id]?.points?.[cid]);
            const defined = vals.filter(v => v !== undefined);
            const differs = defined.length >= 2 && new Set(defined.map(String)).size > 1;
            const tds = vals.map(v => `<td>${esc(v === undefined ? '—' : v)}</td>`).join('');
            return `<tr${differs?' class="disagree"':''}><td><code>${esc(cid)}</code></td>${tds}</tr>`;
          }).join('');
          const issues = M.judges.flatMap(j => (s.by_judge?.[j.id]?.issues || []).map(iss =>
            `<p>[${esc(j.short_label)}] ${esc(`${iss.kind} / ${iss.impact_level} / ${iss.group_id}：${iss.note}；正确依据：${iss.reference}；影响：${iss.impact}`)}</p>`
            + (iss.quote ? `<blockquote>${esc(iss.quote)}</blockquote>` : '')
          )).join('');
          return `<details><summary>${esc(s.slot_id)} · 多评委并排对照</summary><p><a href="${esc(safeURL(s.answer_link))}">原始答案</a></p>`
            + `<div class="scroll"><table class="audit"><thead><tr><th>评委</th><th>基础分</th><th>原则扣分</th><th>上限</th><th>最终分</th><th>准确/覆盖/洞察</th><th>错漏率</th></tr></thead><tbody>${jrows}</tbody></table></div>`
            + (allCritIds.length ? `<div class="scroll"><table class="audit"><thead><tr><th>计分项</th>${M.judges.map(j=>`<th>${esc(j.short_label)}</th>`).join('')}</tr></thead><tbody>${critDiffRows}</tbody></table></div>` : '')
            + issues + '</details>';
        }).join('');
        inner.push(`<details><summary>${esc(col.label)}</summary><div class="scroll"><table class="audit"><thead><tr><th>样本</th><th>综合均分</th><th>分差</th>${jheads}<th>分歧状态</th></tr></thead><tbody>${trows}</tbody></table></div>${cards}</details>`);
      } else {
        const jid = M.multi_judge ? state.judge : null;
        const trows = slist.map(s => {
          const jd = jid ? s.by_judge?.[jid] : null;
          if (jid && !jd) return `<tr><td>${esc(s.slot_id)}</td><td colspan="5" class="muted">当前评委未评</td></tr>`;
          const raw = jd ? jd.raw_quality_text : s.raw_quality_text;
          const pen = jd ? jd.principle_penalty_text : s.principle_penalty_text;
          const cap = jd ? jd.quality_cap_text : s.quality_cap_text;
          const qua = jd ? jd.quality_text : s.quality_text;
          const rat = jd ? jd.rates_text : s.rates_text;
          const aid = jd ? jd.anonymous_id : s.anonymous_id;
          return `<tr><td>${esc(aid)}</td><td>${esc(raw)}</td><td>${esc(pen)}</td><td>${esc(cap)}</td><td>${esc(qua)}</td><td>${esc(rat)}</td></tr>`;
        }).join('');
        const cards = slist.map(s => {
          const jd = jid ? s.by_judge?.[jid] : null;
          if (jid && !jd) return '';
          const aid = jd ? jd.anonymous_id : s.anonymous_id;
          const auditObj = jd ? {points:jd.points, notes:jd.notes, presentation_notes:jd.presentation_notes, review_notes:jd.review_notes} : s.audit;
          const issues = (jd ? jd.issues : s.issues) || [];
          const issHtml = issues.map(iss => `<p>${esc(`${iss.kind} / ${iss.impact_level} / ${iss.group_id}：${iss.note}；正确依据：${iss.reference}；影响：${iss.impact}`)}</p>` + (iss.quote ? `<blockquote>${esc(iss.quote)}</blockquote>` : '')).join('');
          return `<details><summary>${esc(aid)} · 评分依据</summary><p><a href="${esc(safeURL(s.answer_link))}">原始答案</a></p><pre>${esc(JSON.stringify(auditObj, null, 2))}</pre>${issHtml}</details>`;
        }).join('');
        inner.push(`<details><summary>${esc(col.label)}</summary><div class="scroll"><table class="audit"><thead><tr><th>样本</th><th>基础分</th><th>原则扣分</th><th>上限</th><th>最终分</th><th>错误率 / 遗漏率（辅助）</th></tr></thead><tbody>${trows}</tbody></table></div>${cards}</details>`);
      }
    }
    if (inner.length) parts.push(`<details data-audit-topic="${esc(topic.id)}"><summary>${esc(topic.short_title)}：逐份基础分、扣分、封顶和证据</summary>${inner.join('')}</details>`);
  }
  host.innerHTML = parts.join('') || '<p class="muted">当前筛选下无高分歧样本。</p>';
}
function applyTheme(){
  if (document.documentElement && document.documentElement.setAttribute){
    document.documentElement.setAttribute('data-theme', state.theme);
  }
  renderControls();
}
function toggleTheme(){ state.theme = state.theme === 'light' ? 'dark' : 'light'; applyTheme(); }
function renderMatrix(){ renderControls(); renderHeaders(); renderConsistency(); renderBody(); renderAudit(); }
function setJudge(id){ state.judge = id; renderMatrix(); }
function setDisagreementOnly(flag){ state.disagreementOnly = Boolean(flag); renderMatrix(); }
document.addEventListener('click', e => {
  const t = e.target && e.target.closest ? e.target.closest('button') : null;
  if (!t || t.disabled) return;
  if (t.dataset.judge) setJudge(t.dataset.judge);
  else if (t.id === 'disagreementOnlyBtn') setDisagreementOnly(!state.disagreementOnly);
  else if (t.id === 'themeToggleBtn') toggleTheme();
});
applyTheme();
renderMatrix();
'''


def render_principle_matrix(overview, data):
    """Scheme C Matrix-first report: static first paint + lightweight offline multi-judge switcher."""
    esc = lambda v: html.escape(str(v), quote=True)
    mdata = _build_matrix_payload(overview, data)
    version = mdata["version"]
    three_dimensions = mdata["three_dimensions"]
    multi = mdata["multi_judge"]
    col_count = len(mdata["columns"])
    title = f"V{version} 四题紧凑评分报告"
    if multi:
        title += f" · {len(mdata['judges'])} 评委盲评"

    payload_json = (
        json.dumps(mdata, ensure_ascii=False, allow_nan=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )

    if multi:
        tab_btns = [f'<button type="button" class="tab-btn active" data-judge="consensus" aria-pressed="true">多评委综合 ({len(mdata["judges"])})</button>']
        for j in mdata["judges"]:
            tab_btns.append(f'<button type="button" class="tab-btn" data-judge="{esc(j["id"])}" aria-pressed="false">{esc(j["label"])}</button>')
        tabs_static = '<div class="tab-group" id="judgeTabs" role="group" aria-label="评审模型视角">' + "".join(tab_btns) + "</div>"
    else:
        tabs_static = '<div class="tab-group" id="judgeTabs" role="group" aria-label="评审模型视角"></div>'

    dis_btn = (
        f'<button type="button" class="filter-btn" id="disagreementOnlyBtn" aria-pressed="false">仅看高分歧 ({mdata["high_disagreement_count"]})</button>'
        if multi else '<button type="button" class="filter-btn" id="disagreementOnlyBtn" hidden aria-pressed="false">仅看高分歧 (0)</button>'
    )

    head_cells = ["<th>题目</th>"]
    for col in mdata["columns"]:
        htags = []
        if multi and col["self_judge_ids"]:
            htags.append('<span class="h-tag self-tag" title="多评委中包含与该被测模型同源的评委">含同源评委</span>')
        if multi and col.get("coverage_note"):
            htags.append(f'<span class="h-tag cov-tag" title="该模型列由部分评委覆盖">{esc(col["coverage_note"])}</span>')
        tags_html = '<div class="h-tags">' + "".join(htags) + "</div>" if htags else ""
        head_cells.append(f'<th><div class="col-name">{esc(col["label"])}</div><small class="col-mode">{esc(col["mode_label"])}</small>{tags_html}</th>')

    base_desc = "基础分：准确性70 + 覆盖20 + 洞察10。表达仅作非计分备注。" if three_dimensions else "基础分：准确性50 + 覆盖20 + 洞察10 + 表达20。"
    footer_lead = (
        f"多评委盲评报告（{len(mdata['judges'])} 位独立评委）；各评委原始判断均完整保留，综合均分、分拆结果与高分歧标记同步展示，不以平均分掩盖分歧。"
        if multi else
        "本页展示最终封存评分结果；零新增采样，费用与执行用量沿用原记录，未知仍未知。完整原始数据与复评溯源记录保留在 comparison-data.json 与 grading-details.json。"
    )
    assessment = data.get("assessment") or {}
    footer_lines = [*(assessment.get("limitations") or []), footer_lead, "历史Codex为max/工程只读，计请求至答案交付；Neon为Extra/xhigh/Full Access，计CLI启动至退出，包含启动开销。"]
    meta_pills = [
        f'<span class="meta-pill">V{version} 原则评分</span>',
        '<span class="meta-pill">最终分 · 时长（min）</span>',
        '<span class="meta-pill">每题 n=5 · 均值/中位数</span>',
    ]
    if multi:
        meta_pills.insert(1, f'<span class="meta-pill accent">{len(mdata["judges"])} 评委独立盲评</span>')

    parts = [f'''<!doctype html><html lang="zh-CN" data-theme="dark"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)}</title><style>
:root{{--bg:#0b0e14;--surface:#121722;--surface-2:#171e2c;--surface-3:#1f293d;--dim-well:rgba(255,255,255,.032);--border:rgba(148,163,184,.14);--border-strong:rgba(148,163,184,.26);--text:#f1f5f9;--text-2:#94a3b8;--text-3:#64748b;--accent:#60a5fa;--accent-bg:rgba(59,130,246,.14);--best:#34d399;--err:#fb7185;--err-bg:rgba(244,63,94,.09);--err-border:rgba(244,63,94,.42);--dis:#c084fc;--dis-bg:rgba(168,85,247,.10);--dis-border:rgba(168,85,247,.46);--self:#fbbf24;--self-bg:rgba(245,158,11,.12);--self-border:rgba(245,158,11,.30);--chip-bg:rgba(148,163,184,.08);--chip-active-bg:rgba(59,130,246,.22);--chip-active-border:rgba(96,165,250,.55);--shadow:0 10px 30px rgba(0,0,0,.28)}}
html[data-theme="light"]{{--bg:#f5f7fb;--surface:#ffffff;--surface-2:#f1f5f9;--surface-3:#e2e8f0;--dim-well:rgba(15,23,42,.032);--border:rgba(15,23,42,.09);--border-strong:rgba(15,23,42,.18);--text:#0f172a;--text-2:#475569;--text-3:#94a3b8;--accent:#2563eb;--accent-bg:rgba(37,99,235,.09);--best:#059669;--err:#e11d48;--err-bg:rgba(225,29,72,.06);--err-border:rgba(225,29,72,.35);--dis:#7c3aed;--dis-bg:rgba(124,58,237,.07);--dis-border:rgba(124,58,237,.38);--self:#b45309;--self-bg:rgba(217,119,6,.10);--self-border:rgba(217,119,6,.28);--chip-bg:rgba(15,23,42,.05);--chip-active-bg:rgba(37,99,235,.12);--chip-active-border:rgba(37,99,235,.42);--shadow:0 6px 24px rgba(15,23,42,.06)}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:14px/1.55 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}}
main{{max-width:1420px;margin:0 auto;padding:24px 22px 48px}}main[data-cols="1"]{{max-width:740px}}main[data-cols="2"]{{max-width:980px}}main[data-cols="3"]{{max-width:1120px}}main[data-cols="1"] .matrix th:first-child,main[data-cols="1"] .matrix td:first-child{{width:165px}}
h1{{font-size:23px;font-weight:700;letter-spacing:-.01em;margin:0}}h2{{font-size:16px;font-weight:650;margin:0 0 10px}}p{{margin:6px 0}}small,.muted{{color:var(--text-2)}}a{{color:var(--accent);text-decoration:none}}a:hover{{text-decoration:underline}}
.page-head{{display:flex;flex-wrap:wrap;gap:12px 18px;align-items:flex-start;justify-content:space-between;margin-bottom:14px}}.head-title{{display:flex;flex-direction:column;gap:7px}}
.meta-pills{{display:flex;flex-wrap:wrap;gap:6px}}.meta-pill{{display:inline-flex;align-items:center;padding:2px 9px;border-radius:999px;background:var(--surface);border:1px solid var(--border);color:var(--text-2);font-size:11.5px;white-space:nowrap}}.meta-pill.accent{{background:var(--accent-bg);border-color:transparent;color:var(--accent);font-weight:550}}
.nav-pills{{display:flex;flex-wrap:wrap;gap:6px;align-items:center}}.nav-pill{{display:inline-flex;align-items:center;padding:5px 11px;border-radius:7px;background:var(--surface);border:1px solid var(--border);color:var(--text-2);font-size:12.5px;font-weight:500;cursor:pointer;font-family:inherit;transition:background .15s,color .15s,border-color .15s}}.nav-pill:hover{{background:var(--surface-2);color:var(--text);text-decoration:none;border-color:var(--border-strong)}}.nav-pill.primary{{background:var(--accent-bg);color:var(--accent);border-color:transparent;font-weight:600}}.nav-pill.primary:hover{{border-color:var(--accent)}}
.toolbar{{display:flex;flex-wrap:wrap;gap:10px 14px;align-items:center;justify-content:space-between;margin-bottom:10px}}.toolbar[hidden]{{display:none}}
.tab-group{{display:inline-flex;flex-wrap:wrap;gap:3px;padding:3px;border-radius:9px;background:var(--surface);border:1px solid var(--border)}}.tab-group:empty{{display:none}}
.tab-btn{{appearance:none;border:0;background:transparent;color:var(--text-2);padding:5px 13px;border-radius:6px;cursor:pointer;font:inherit;font-size:13px;font-weight:500;transition:background .15s,color .15s}}.tab-btn:hover{{color:var(--text)}}.tab-btn.active{{background:var(--surface-3);color:var(--text);font-weight:600;box-shadow:0 1px 2px rgba(0,0,0,.15)}}
.filter-btn{{appearance:none;border:1px solid var(--border);background:var(--surface);color:var(--text-2);padding:5px 12px;border-radius:8px;cursor:pointer;font:inherit;font-size:12.5px;font-weight:500}}.filter-btn:hover{{border-color:var(--border-strong);color:var(--text)}}.filter-btn.active{{background:var(--dis-bg);border-color:var(--dis-border);color:var(--dis);font-weight:600}}
.tab-btn:focus-visible,.filter-btn:focus-visible,.nav-pill:focus-visible{{outline:2px solid var(--accent);outline-offset:2px}}
.consistency-banner{{margin:0 0 12px;padding:8px 13px;background:var(--surface);border:1px solid var(--border);border-radius:9px;font-size:12.5px;color:var(--text-2)}}.consistency-banner[hidden]{{display:none}}.consistency-row{{display:flex;flex-wrap:wrap;gap:6px 16px;align-items:center}}.c-item{{display:inline-flex;align-items:baseline;gap:5px;white-space:nowrap}}.c-item strong{{color:var(--text);font-weight:600}}.c-dim{{color:var(--text-3);font-size:11.5px}}.c-item.dis strong{{color:var(--dis)}}
.panel{{background:var(--surface);border:1px solid var(--border);border-radius:12px;box-shadow:var(--shadow)}}.matrix-panel{{overflow:hidden}}.scroll{{overflow:auto}}
table{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}}
.matrix{{width:100%;min-width:980px}}main[data-cols="1"] .matrix{{min-width:0}}main[data-cols="2"] .matrix,main[data-cols="3"] .matrix{{min-width:560px}}
.matrix th,.matrix td{{border-bottom:1px solid var(--border);text-align:center;padding:12px 10px;vertical-align:middle}}
.matrix tbody tr:last-child th,.matrix tbody tr:last-child td{{border-bottom:0}}
.matrix thead th{{background:var(--surface-2);padding:12px 10px;vertical-align:top}}
.matrix th:first-child,.matrix td:first-child{{text-align:left;white-space:nowrap;padding-left:16px;padding-right:14px;font-weight:600;color:var(--text)}}
.matrix thead th:first-child{{color:var(--text-2);font-weight:600;font-size:12.5px;vertical-align:middle}}
.col-name{{font-size:14px;font-weight:650;color:var(--text)}}.col-mode{{display:block;font-size:11px;font-weight:450;color:var(--text-3);margin-top:1px}}
.h-tags{{display:flex;flex-wrap:wrap;gap:4px;justify-content:center;margin-top:5px}}.h-tag{{display:inline-flex;align-items:center;padding:1px 6px;border-radius:4px;font-size:10.5px;font-weight:500;line-height:1.4}}.self-tag{{background:var(--self-bg);border:1px solid var(--self-border);color:var(--self)}}.cov-tag{{background:var(--chip-bg);border:1px solid var(--border);color:var(--text-2)}}
.cell-top{{display:flex;align-items:baseline;justify-content:center;gap:7px;line-height:1.15}}.score{{font-size:21px;font-weight:700;letter-spacing:-.02em;color:var(--text)}}.score.best{{color:var(--best)}}.time{{font-size:12px;font-weight:500;color:var(--text-3);white-space:nowrap}}
.cell-status{{display:flex;flex-wrap:wrap;gap:4px;align-items:center;justify-content:center;min-height:20px;margin-top:5px}}
.st-pill{{display:inline-flex;align-items:center;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:550;line-height:1.45;white-space:nowrap}}.st-ok{{color:var(--text-3);font-weight:450;padding:1px 2px}}.st-err{{background:var(--err-bg);border:1px solid var(--err-border);color:var(--err)}}.st-dis{{background:var(--dis-bg);border:1px solid var(--dis-border);color:var(--dis)}}
.matrix td.risk{{background:var(--err-bg);box-shadow:inset 0 2px 0 0 var(--err-border)}}.matrix td.disagree{{background:var(--dis-bg);box-shadow:inset 0 2px 0 0 var(--dis-border)}}.matrix td.risk.disagree{{background:var(--err-bg);box-shadow:inset 0 2px 0 0 var(--dis-border)}}.unjudged{{opacity:.62}}
.matrix tr.summary th,.matrix tr.summary td{{background:var(--surface-2);border-top:1px solid var(--border-strong);padding-top:13px;padding-bottom:13px}}
.score-stack{{margin-top:7px;display:flex;flex-direction:column;gap:6px;align-items:stretch}}
.judge-strip{{display:flex;flex-wrap:nowrap;gap:4px;justify-content:center;width:100%}}.judge-strip.wrap{{flex-wrap:wrap}}
.j-chip{{display:inline-flex;gap:4px;align-items:baseline;background:var(--chip-bg);border:1px solid transparent;border-radius:6px;padding:2px 6px;font-size:11px;font-weight:450;white-space:nowrap;line-height:1.35}}.j-name{{color:var(--text-3)}}.j-val{{color:var(--text);font-weight:600}}.j-chip.missing{{opacity:.45}}.j-chip.missing .j-val{{color:var(--text-3);font-weight:400}}.j-chip.active{{background:var(--chip-active-bg);border-color:var(--chip-active-border)}}.j-chip.active .j-name{{color:var(--accent)}}.j-chip.dim{{opacity:.48}}.j-partial{{background:var(--self-bg);border-color:var(--self-border);color:var(--self)}}
.dimension-scores{{display:grid;grid-template-columns:repeat(var(--dimension-count),minmax(0,1fr));gap:4px;width:100%;background:var(--dim-well);border-radius:7px;padding:5px 4px}}.dimension-scores>div{{white-space:nowrap;line-height:16px}}.dimension-label{{display:block;font-size:10px;font-weight:450;color:var(--text-3)}}.dimension-value{{font-size:12px;font-weight:600;color:var(--text)}}.dimension-maximum{{font-size:10px;font-weight:400;color:var(--text-3)}}
.dimension-scores .dim-full .dimension-value{{color:var(--text-2);font-weight:500}}.dimension-scores .dim-drop .dimension-value{{color:var(--err);font-weight:700}}.dimension-scores .dim-insight .dimension-value{{color:var(--text);font-weight:650}}.dim-mixed{{font-size:11px;padding:4px}}
.matrix-caption{{font-size:12px;color:var(--text-3);margin:10px 2px 14px}}
.callout{{border-left:3px solid var(--accent);padding:10px 14px;background:var(--surface);border-top:1px solid var(--border);border-right:1px solid var(--border);border-bottom:1px solid var(--border);border-radius:0 9px 9px 0;margin:0 0 14px;font-size:13.5px;color:var(--text)}}
.rules-fold,.audit-panel{{padding:14px 18px;margin-bottom:14px}}.rules-fold>summary{{cursor:pointer;font-weight:600;color:var(--text-2);font-size:13.5px;list-style:none;display:flex;align-items:center;gap:6px}}.rules-fold>summary::-webkit-details-marker{{display:none}}.rules-fold>summary::before{{content:"▸";color:var(--text-3);transition:transform .15s}}.rules-fold[open]>summary::before{{transform:rotate(90deg)}}.rules-fold .rules-body{{margin-top:12px}}
.rules-table th,.rules-table td{{border-bottom:1px solid var(--border);padding:7px 10px;font-size:12.5px;text-align:center}}.rules-table th{{background:var(--surface-2);color:var(--text-2)}}.rules-table th:first-child,.rules-table td:first-child{{text-align:left}}
.audit-panel details{{border-top:1px solid var(--border);margin-top:10px;padding-top:10px}}.audit-panel>div>details:first-child{{border-top:0;margin-top:0;padding-top:0}}
summary{{cursor:pointer;color:var(--accent);font-weight:550}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;background:var(--surface-2);border:1px solid var(--border);border-radius:8px;padding:10px 12px;color:var(--text-2)}}blockquote{{font-size:12.5px;color:var(--text-2);border-left:2px solid var(--border-strong);margin:6px 0 10px;padding-left:12px}}
.audit{{margin:8px 0}}.audit th,.audit td{{border-bottom:1px solid var(--border);font-size:12px;padding:7px 10px;text-align:center}}.audit th{{background:var(--surface-2);color:var(--text-2);font-weight:600}}.audit tr.disagree td{{background:var(--dis-bg)}}
.footer{{font-size:12px;color:var(--text-3);margin-top:18px;line-height:1.6}}
@media(max-width:700px){{main{{padding:16px 12px}}h1{{font-size:20px}}.page-head{{flex-direction:column}}}}
</style></head><body><main data-cols="{col_count}">
<header class="page-head">
  <div class="head-title">
    <h1>{esc(title)}</h1>
    <div class="meta-pills">{"".join(meta_pills)}</div>
  </div>
  <nav class="nav-pills" aria-label="视图与导出">
    <a class="nav-pill primary" href="detail.html">图表详情</a>
    <a class="nav-pill" href="compact.html">原紧凑版</a>
    <a class="nav-pill" href="question-overview.html">逐题汇总</a>
    <a class="nav-pill" href="question-overview.csv">CSV</a>
    <a class="nav-pill" href="comparison-data.json">JSON</a>
    <a class="nav-pill" href="comparison.zip">结果包</a>
    <button type="button" class="nav-pill theme-btn" id="themeToggleBtn" aria-label="切换深浅色主题">浅色</button>
  </nav>
</header>
<div class="toolbar"{"" if multi else " hidden"}>{tabs_static}{dis_btn}</div>
<div class="consistency-banner" id="consistencyBanner"{"" if multi else " hidden"}></div>
<div class="panel matrix-panel scroll"><table class="matrix"><thead><tr id="matrixHeadRow">{"".join(head_cells)}</tr></thead><tbody id="matrixBody">{_render_static_matrix_body(mdata)}</tbody></table></div>
<p class="matrix-caption">每格顶部为最终分（同行最高绿色高亮）与交付时长中位数（min）；下方并列展示各评委分拆与三维基础分（满分弱化、扣分标红）。最终分另受原则扣分和封顶影响，可能低于维度之和；四题均值只描述本组样本。</p>
<div class="callout">{esc(assessment.get("conclusion") or "先看错误与遗漏，再比较最终分和时长；不同执行条件保持独立。")}</div>
<details class="panel rules-fold"><summary>原则规则与分数构成（V{version} 扣分与封顶表）</summary><div class="rules-body"><p>{esc(base_desc)}最终分 = max(0, min(基础分 − 原则扣分, 最低适用上限))。</p><div class="scroll"><table class="rules-table"><tr><th>影响</th><th>错误：额外扣分 / 上限</th><th>遗漏：额外扣分 / 上限</th></tr><tr><td>核心结论</td><td>25 / 59</td><td>15 / 69</td></tr><tr><td>关键子结论</td><td>10 / 79</td><td>6 / 84</td></tr><tr><td>一般实质问题</td><td>3 / 89</td><td>2 / 100</td></tr></table></div><p class="muted"><small>同因问题只罚一次；同因的错误和下游遗漏不叠罚。核验点重要性权重3/2/1只计算辅助错漏比例，不能用多写正确句子稀释处罚。未提出可选洞察不算遗漏。</small></p></div></details>
<section class="panel audit-panel"><h2>逐份评分与证据审计</h2><div id="auditSection">{_render_static_audit_section(mdata)}</div></section>
<footer class="footer">{"".join(f"<p>{esc(text)}</p>" for text in footer_lines)}</footer>
<script id="matrix-data" type="application/json">{payload_json}</script>
<script>{MATRIX_INLINE_SCRIPT}</script>
</main></body></html>''']
    return "".join(parts)
