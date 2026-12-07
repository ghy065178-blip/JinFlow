# -*- coding: utf-8 -*-
"""报名信息配置 ↔ 提交数据的翻译、校验与最终 entryAttributes 构建。

与旧版 auto_submit.py 第六、七、八节逐行等价：
  * config_to_chosen / chosen_to_config 保持按「字段中文标签」存储的格式；
  * build_attributes 是提交数据的唯一出口，输出与旧版完全一致；
  * fill_form 的填写算法不变，仅把 input() 换成可注入的 InputProvider。
"""
import re

from .constants import CONFIG_LINK_KEY, UNSUPPORTED_TOKENS
from .rules import is_visible

# 常见高校/活动报名同义字段组（仅在启用 smart_match 且精确标签未命中时启用）
BUILTIN_SYNONYM_GROUPS = (
    ("姓名", "真实姓名", "本人姓名", "学生姓名", "报名人姓名", "参赛者姓名", "名字"),
    ("学号", "学工号", "学号/工号", "学号或工号", "学生学号", "校园卡号", "一卡通号"),
    ("电话", "手机号", "手机号码", "联系电话", "手机", "联系方式", "移动电话",
     "本人电话", "本人手机号", "个人电话"),
    ("学院", "所在学院", "所属学院", "院系", "所在院系", "所属院系", "培养单位",
     "学院/系", "学院名称", "二级学院"),
    ("专业", "所学专业", "专业名称", "所在专业", "就读专业", "专业全称"),
    ("年级", "所在年级", "入学年级", "当前年级", "学生年级"),
    ("班级", "所在班级", "行政班", "行政班级", "专业班级", "班级名称"),
    ("培养层次", "学历层次", "学生类别", "学历", "培养类别", "学位类别",
     "本硕博", "在读学历"),
    ("校区", "所在校区", "所属校区", "就读校区"),
    ("邮箱", "电子邮箱", "电子邮件", "常用邮箱", "个人邮箱", "email", "e-mail"),
    ("身份证号", "身份证号码", "身份证", "居民身份证号", "证件号码"),
    ("性别",),
    ("微信号", "微信", "微信账号", "个人微信"),
    ("qq", "qq号", "qq号码"),
    ("宿舍", "宿舍号", "寝室", "寝室号", "宿舍楼栋及房号"),
    ("导师", "导师姓名", "指导教师", "研究生导师"),
    ("辅导员", "辅导员姓名"),
    ("政治面貌",),
    ("民族",),
    ("籍贯",),
)

_LEADING_NUM_RE = re.compile(
    r"^\s*(?:[QqＱ]?\d+\s*[.、:：)\）]|[\(（]\d+[\)）])\s*")
_TRAILING_PUNCT_RE = re.compile(r"[\s:：?？*＊]+$")
_HINT_PAREN_RE = re.compile(
    r"[\(（]\s*(?:必填|选填|可多选|单选|多选|请[^\)）]*|如[:：]?[^\)）]*|"
    r"例[:：]?[^\)）]*|仅[^\)）]*|限[^\)）]*|真实|准确)\s*[\)）]\s*$")
_POLITE_PREFIX_RE = re.compile(r"^(?:请问)?(?:您的|你的|请填写|请输入|请选择)")
_QUALIFIER_GUARDS = ("紧急", "家长", "父亲", "母亲", "监护人", "配偶", "队友")
_PERSONAL_KEYWORDS = (
    "姓名", "名字", "学号", "工号", "卡号", "电话", "手机", "联系方式",
    "身份证", "证件", "微信", "qq", "邮箱", "email", "宿舍", "寝室",
)


def normalize_field_label(label):
    """把表单字段标签归一化为可比对词干，保留『紧急联系人』等语义限定词。"""
    s = str(label or "").strip()
    if not s:
        return ""
    s = _LEADING_NUM_RE.sub("", s).strip()
    s = _TRAILING_PUNCT_RE.sub("", s).strip()
    s = _HINT_PAREN_RE.sub("", s).strip()
    s = _TRAILING_PUNCT_RE.sub("", s).strip()
    if not any(g in s for g in _QUALIFIER_GUARDS):
        stripped = _POLITE_PREFIX_RE.sub("", s).strip()
        if len(stripped) >= 2:
            s = stripped
    s = re.sub(r"\s+", "", s).lower()
    return s


def parse_custom_aliases(alias_text):
    """解析用户自定义同义词行（每行一组，支持 = / : / 逗号 / 斜杠分隔）。"""
    if not alias_text:
        return []
    groups = []
    lines = alias_text if isinstance(alias_text, (list, tuple)) \
        else str(alias_text).splitlines()
    for line in lines:
        raw = str(line or "").strip()
        if not raw or raw.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[=:：,，/、;；]+", raw) if p.strip()]
        if len(parts) >= 2:
            groups.append(tuple(parts))
    return groups


def _build_synonym_index(custom_aliases=None):
    index = {}
    all_groups = list(BUILTIN_SYNONYM_GROUPS) + parse_custom_aliases(custom_aliases)
    for gid, group in enumerate(all_groups):
        norms = [normalize_field_label(item) for item in group]
        norms = [n for n in norms if n]
        if not norms:
            continue
        # 若与已有词组有交集则合并到同一组编号
        existing = next((index[n] for n in norms if n in index), gid)
        for n in norms:
            index[n] = existing
    return index


def is_likely_personal_field(label):
    """判断字段是否大概率因人而异（姓名/学号/电话/微信等），供多任务补填分栏。"""
    norm = normalize_field_label(label)
    return any(k in norm for k in _PERSONAL_KEYWORDS)


class InputProvider:
    """填写缺失字段时的应答来源（GUI 弹窗 / 自动应答 / 控制台）。"""

    def ask_text(self, field, default_code):
        return default_code or ""

    def ask_single(self, field, default_code):
        return default_code

    def ask_multi(self, field, default_codes):
        return default_codes or []


class DefaultProvider(InputProvider):
    """自动应答：一律沿用配置文件中的旧值/默认值，不弹窗。"""


def load_config(path):
    import json
    import os
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fp:
                return json.load(fp)
        except Exception:
            return {}
    return {}


def save_config(path, cfg):
    import json
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(cfg, fp, ensure_ascii=False, indent=2)


def config_to_chosen(cfg, fields):
    """把 JSON 中按标签存的中文值，翻译成 {apiCode: 编码/文本}。

    找不到匹配字段或选项的旧值自动忽略（换表单后不会误用）。
    """
    chosen = {}
    for f in fields:
        raw = cfg.get(f["label"])
        if raw is None or raw == "":
            continue
        if f["choices"]:
            name_map = {n: v for v, n in f["choices"]}
            if f["multi"]:
                items = raw if isinstance(raw, list) else \
                    [x.strip() for x in str(raw).replace("，", ",").split(",")]
                codes = [name_map[n] for n in items if n in name_map]
                if codes:
                    chosen[f["api"]] = codes
            else:
                if str(raw) in name_map:
                    chosen[f["api"]] = name_map[str(raw)]
        else:
            chosen[f["api"]] = str(raw)
    return chosen


def chosen_to_config(form_url, fields, chosen):
    """把当前选择转回可手编的中文配置（仅保留本次表单字段）。"""
    cfg = {CONFIG_LINK_KEY: form_url}
    for f in fields:
        v = chosen.get(f["api"])
        if v is None or v == "" or v == []:
            continue
        if f["choices"]:
            name_map = {val: n for val, n in f["choices"]}
            if f["multi"]:
                cfg[f["label"]] = [name_map.get(x, x) for x in v]
            else:
                cfg[f["label"]] = name_map.get(v, v)
        else:
            cfg[f["label"]] = v
    return cfg


def unsupported_field(field):
    return any(tok in field["typename"].lower() for tok in UNSUPPORTED_TOKENS)


def fill_form(fields, rules, chosen, provider=None, only_missing=False):
    """按表单顺序逐项填写；每填一个选项就重新计算后续字段可见性。

    only_missing=True 时只补填当前缺失/无效的必填项。
    """
    provider = provider or DefaultProvider()
    for f in fields:
        if not is_visible(f, rules, chosen):
            chosen.pop(f["api"], None)
            continue

        cur = chosen.get(f["api"])
        valid = True
        if f["choices"]:
            valid_codes = {v for v, _n in f["choices"]}
            if f["multi"]:
                valid = isinstance(cur, list) and cur and \
                        all(x in valid_codes for x in cur)
            else:
                valid = cur in valid_codes
        else:
            valid = bool(cur) or not f["required"]
        if only_missing and valid:
            continue

        if unsupported_field(f):
            raise ValueError(
                f"字段【{f['label']}】的类型 {f['typename']} 暂不支持自动填写"
                f"（如附件/矩阵/支付等），请在网页端手动填写或联系脚本维护。")

        if f["choices"]:
            if f["multi"]:
                chosen[f["api"]] = provider.ask_multi(
                    f, cur if isinstance(cur, list) else [])
            else:
                chosen[f["api"]] = provider.ask_single(f, cur)
        else:
            chosen[f["api"]] = provider.ask_text(
                f, cur if isinstance(cur, str) else "")
    return chosen


def display_rows(fields, rules, chosen):
    """等价于旧版 show_info()，以数据形式返回当前可见字段的展示值。"""
    rows = []
    for f in fields:
        if not is_visible(f, rules, chosen):
            continue
        v = chosen.get(f["api"])
        if f["choices"]:
            name_map = {val: n for val, n in f["choices"]}
            if f["multi"]:
                text = "、".join(name_map.get(x, x) for x in (v or [])) or "（未选）"
            else:
                text = name_map.get(v, "（未选）")
        else:
            text = v if v else "（未填）"
        rows.append((f["label"], text))
    return rows


def build_attributes(fields, rules, chosen):
    """只提交当前可见字段，单选交编码、多选交编码数组、文本交字符串。

    返回 (attributes, display)；attributes 即最终 entryAttributes。
    """
    attributes, display = {}, {}
    for f in fields:
        if not is_visible(f, rules, chosen):
            continue
        api = f["api"]
        v = chosen.get(api)
        if f["choices"]:
            name_map = {val: n for val, n in f["choices"]}
            if f["multi"]:
                codes = v or []
                bad = [x for x in codes if x not in name_map]
                if bad:
                    raise ValueError(f"【{f['label']}】存在无效选项编码：{bad}")
                attributes[api] = codes
                display[api] = "、".join(name_map.get(x, x) for x in codes)
            else:
                if v not in name_map:
                    raise ValueError(f"【{f['label']}】未选择有效选项。")
                attributes[api] = v
                display[api] = name_map[v]
        else:
            if f["required"] and not v:
                raise ValueError(f"【{f['label']}】为必填项但内容为空。")
            attributes[api] = v if v is not None else ""
            display[api] = str(attributes[api])
    return attributes, display


def _translate_raw_value(field, raw, allow_strip=False):
    """将配置中的单个原始值翻译为字段内部编码/字符串；不匹配返回 None。"""
    if raw is None or raw == "" or raw == []:
        return None
    choices = field.get("choices") or []
    if choices:
        name_map = {n: v for v, n in choices}
        stripped_map = {str(n).strip(): v for v, n in choices} if allow_strip else {}
        code_map = {str(v): v for v, _n in choices} if allow_strip else {}
        if field.get("multi"):
            items = raw if isinstance(raw, list) else \
                [x.strip() for x in str(raw).replace("，", ",").split(",")]
            codes = []
            for item in items:
                s = str(item)
                if s in name_map:
                    codes.append(name_map[s])
                elif allow_strip and s.strip() in stripped_map:
                    codes.append(stripped_map[s.strip()])
                elif allow_strip and s.strip() in code_map:
                    codes.append(code_map[s.strip()])
            return codes if codes else None
        s = str(raw)
        if s in name_map:
            return name_map[s]
        if allow_strip and s.strip() in stripped_map:
            return stripped_map[s.strip()]
        if allow_strip and s.strip() in code_map:
            return code_map[s.strip()]
        return None
    text = str(raw).strip() if allow_strip else str(raw)
    return text if text != "" else None


def match_config_to_chosen(cfg, fields, smart_match=True, custom_aliases=None):
    """增强版配置翻译：优先精确匹配标签，未命中时按归一化词干与同义词组匹配。

    返回 (chosen, alias_hits)；alias_hits 记录每条同义命中，便于终端透明打印。
    当 smart_match=False 时与 config_to_chosen(cfg, fields) 完全等价。
    """
    if not smart_match:
        return config_to_chosen(cfg, fields), []

    cfg = cfg or {}
    chosen = {}
    alias_hits = []
    syn_index = _build_synonym_index(custom_aliases)

    # 预先整理配置中的候选键（保持写入顺序）
    cfg_entries = []
    for key, val in cfg.items():
        if key == CONFIG_LINK_KEY or val is None or val == "" or val == []:
            continue
        norm_k = normalize_field_label(key)
        if norm_k:
            cfg_entries.append((key, norm_k, syn_index.get(norm_k), val))

    for f in fields:
        # 1) 精确标签优先
        if f["label"] in cfg:
            translated = _translate_raw_value(f, cfg.get(f["label"]),
                                              allow_strip=True)
            if translated is not None:
                chosen[f["api"]] = translated
                continue

        # 2) 归一化词干相同 / 同义词组匹配
        norm_f = normalize_field_label(f["label"])
        if not norm_f:
            continue
        group_f = syn_index.get(norm_f)
        for src_key, norm_k, group_k, raw_val in cfg_entries:
            same_stem = (norm_k == norm_f)
            same_group = (group_f is not None and group_k == group_f)
            if not (same_stem or same_group):
                continue
            translated = _translate_raw_value(f, raw_val, allow_strip=True)
            if translated is not None:
                chosen[f["api"]] = translated
                if src_key != f["label"]:
                    alias_hits.append({
                        "api": f["api"],
                        "form_label": f["label"],
                        "source_key": src_key,
                    })
                break

    return chosen, alias_hits


def inspect_form_readiness(cfg, fields, rules, smart_match=True,
                           custom_aliases=None):
    """无副作用评估一份配置在当前表单下是否可直接提交，以及缺失哪些可见必填项。"""
    chosen, alias_hits = match_config_to_chosen(
        cfg, fields, smart_match=smart_match, custom_aliases=custom_aliases)
    working = dict(chosen)
    missing_fields = []
    unsupported_fields = []

    for f in fields:
        if not is_visible(f, rules, working):
            working.pop(f["api"], None)
            continue
        cur = working.get(f["api"])
        if f["choices"]:
            valid_codes = {v for v, _n in f["choices"]}
            if f["multi"]:
                valid = (isinstance(cur, list) and bool(cur)
                         and all(x in valid_codes for x in cur)) \
                    or (not f.get("required") and not cur)
            else:
                valid = (cur in valid_codes) or (not f.get("required") and not cur)
        else:
            valid = bool(cur) or not f.get("required")

        if valid:
            # 非必填选择题且为空时，顺便检查 build_attributes 的约定
            if f["choices"] and not f["multi"] and cur not in {v for v, _n in f["choices"]}:
                # 注意：build_attributes 对所有可见单选均要求选择有效选项（与旧版一致）
                valid = False

        if not valid:
            if unsupported_field(f):
                unsupported_fields.append(f)
            else:
                missing_fields.append(f)

    if unsupported_fields or missing_fields:
        return {
            "ready": False,
            "chosen": working,
            "alias_hits": alias_hits,
            "missing_fields": missing_fields,
            "unsupported_fields": unsupported_fields,
            "attributes": {},
            "display": {},
        }

    try:
        attributes, display = build_attributes(fields, rules, working)
    except ValueError as err:
        return {
            "ready": False,
            "chosen": working,
            "alias_hits": alias_hits,
            "missing_fields": missing_fields,
            "unsupported_fields": unsupported_fields,
            "error": str(err),
            "attributes": {},
            "display": {},
        }

    return {
        "ready": True,
        "chosen": working,
        "alias_hits": alias_hits,
        "missing_fields": [],
        "unsupported_fields": [],
        "attributes": attributes,
        "display": display,
    }
