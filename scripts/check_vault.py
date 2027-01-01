#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""易混词库体检脚本。

用法：python3 scripts/check_vault.py

检查：frontmatter YAML 合法性、必需字段、断链 [[ ]]、重复文件名、簇与词条双向引用、
04_暂存区 待归类词条的字段完整性。
发现错误时退出码为 1，便于在提交前拦截。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_TOP = {".git", ".obsidian", ".trash", "scripts"}
SKIP_LINK_DIRS = {"03_模板"}

CLUSTER_REQ = ["type", "kind", "words", "status", "lapses", "last_lapse", "last_review"]
WORD_REQ = ["type", "word", "pos", "kind", "cluster", "confuses_with", "lapses"]
STAGING_REQ = ["type", "word", "pos", "added", "status", "gloss"]
VALID_KINDS = {"形近", "义近", "音近同源"}

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

CODE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.S)
INLINE_RE = re.compile(r"`[^`\n]*`")
LINK_RE = re.compile(r"\[\[([^\[\]]+?)\]\]")


def rel(path):
    return os.path.relpath(path, ROOT).replace(os.sep, "/")


def all_md_files():
    files = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        rel_dir = rel(dirpath)
        parts = [] if rel_dir == "." else rel_dir.split("/")
        if parts and parts[0] in SKIP_TOP:
            dirnames[:] = []
            continue
        for name in sorted(filenames):
            if name.endswith(".md"):
                files.append(os.path.join(dirpath, name))
    return files


def strip_code(text):
    text = CODE_RE.sub("", text)
    return INLINE_RE.sub("", text)


def extract_links(text):
    """返回正文中所有 wikilink 的目标（去掉 #标题 与 |别名）。"""
    targets = []
    for raw in LINK_RE.findall(strip_code(text)):
        target = raw.split("|", 1)[0].split("#", 1)[0].strip()
        if target:
            targets.append(target)
    return targets


def link_targets_from_value(value):
    """从 frontmatter 的字符串或列表里提取 wikilink 目标。"""
    values = value if isinstance(value, list) else [value]
    out = []
    for item in values:
        if item is None:
            continue
        out.extend(extract_links(str(item)))
    return out


def load_frontmatter(text):
    """返回 (frontmatter dict, 错误信息 or None)。"""
    if not text.startswith("---"):
        return {}, "缺少 frontmatter（文件开头应为 ---）"
    end = text.find("\n---", 3)
    if end == -1:
        return {}, "frontmatter 没有闭合的 ---"
    raw = text[3:end].strip("\n")
    if yaml is None:
        data = {}
        for line in raw.splitlines():
            if ":" in line and not line.startswith((" ", "-", "#")):
                k, v = line.split(":", 1)
                data[k.strip()] = v.strip().strip('"')
        return data, None
    try:
        data = yaml.safe_load(raw) or {}
    except Exception as exc:  # noqa: BLE001
        return {}, "YAML 解析失败: %s" % exc
    if not isinstance(data, dict):
        return {}, "frontmatter 不是键值表"
    return data, None


def main():
    errors = []
    warnings = []
    files = all_md_files()

    md_by_stem = {}
    for path in files:
        stem = os.path.splitext(os.path.basename(path))[0]
        md_by_stem.setdefault(stem.casefold(), []).append(path)

    dupes = {k: v for k, v in md_by_stem.items() if len(v) > 1}
    for stem, paths in sorted(dupes.items()):
        errors.append("重名文件会导致 [[%s]] 歧义: %s" % (stem, ", ".join(rel(p) for p in paths)))

    stem_set = set(md_by_stem)

    clusters, words, staging = {}, {}, {}
    word_owners = {}  # 小写单词 -> [文件路径]，用于检测同一词重复出现
    for path in files:
        text = open(path, encoding="utf-8").read()
        relpath = rel(path)

        # 正文断链检查（模板目录跳过）
        if not (set(relpath.split("/")) & SKIP_LINK_DIRS):
            for target in extract_links(text):
                key = os.path.splitext(os.path.basename(target))[0].casefold()
                if key not in stem_set:
                    errors.append("%s: 断链 [[%s]]" % (relpath, target))

        # 根目录说明文档（AGENTS.md 等）只查断链，不要求 frontmatter
        if relpath.split("/")[0][:3] not in ("00_", "01_", "02_", "03_", "04_"):
            continue

        fm, fm_error = load_frontmatter(text)
        if fm_error:
            errors.append("%s: %s" % (relpath, fm_error))
            continue

        is_cluster = relpath.startswith("01_")
        is_word = relpath.startswith("02_")
        is_staging = relpath.startswith("04_")

        if is_staging and fm.get("type") == "说明":
            continue  # 暂存区的说明文档，不参与词条检查
        if relpath.startswith("01_"):
            clusters[path] = fm
        elif relpath.startswith("02_"):
            words[path] = fm
        elif is_staging:
            staging[path] = fm

        if is_cluster and fm.get("type") != "混淆簇":
            errors.append("%s: type 应为 混淆簇，实际 %r" % (relpath, fm.get("type")))
        if is_word and fm.get("type") != "词条":
            errors.append("%s: type 应为 词条，实际 %r" % (relpath, fm.get("type")))
        if is_staging and fm.get("type") != "暂存词条":
            errors.append("%s: type 应为 暂存词条，实际 %r" % (relpath, fm.get("type")))

        required = CLUSTER_REQ if is_cluster else WORD_REQ if is_word else STAGING_REQ if is_staging else []
        for key in required:
            if key not in fm:
                errors.append("%s: 缺少属性 %s" % (relpath, key))
            elif fm[key] in (None, ""):
                # lapses 为 0 时，last_lapse 允许为空（从未错过）
                if key == "last_lapse":
                    try:
                        if int(fm.get("lapses") or 0) == 0:
                            continue
                    except (TypeError, ValueError):
                        pass
                errors.append("%s: 缺少属性 %s" % (relpath, key))

        kinds = fm.get("kind") or []
        kinds = kinds if isinstance(kinds, list) else [kinds]
        for k in kinds:
            if k and str(k) not in VALID_KINDS:
                errors.append("%s: kind 非法 %r（允许: %s）" % (relpath, k, "/".join(sorted(VALID_KINDS))))

        if is_word or is_staging:
            word_value = str(fm.get("word") or "").strip()
            if word_value:
                word_owners.setdefault(word_value.casefold(), []).append(relpath)
                stem = os.path.splitext(os.path.basename(path))[0]
                if stem.casefold() != word_value.casefold():
                    warnings.append("%s: 文件名与 word 字段 %r 不一致" % (relpath, word_value))

    for word, paths in sorted(word_owners.items()):
        if len(paths) > 1:
            errors.append("单词 %s 重复出现（同一词只能有一篇）: %s" % (word, ", ".join(paths)))

    word_stems = {os.path.splitext(os.path.basename(p))[0].casefold() for p in words}
    cluster_stems = {os.path.splitext(os.path.basename(p))[0].casefold() for p in clusters}

    for path, fm in clusters.items():
        for target in link_targets_from_value(fm.get("words")):
            if target.casefold() not in word_stems:
                errors.append("%s: words 中的 [[%s]] 不是 02_词条 下的词条" % (rel(path), target))
        if not str(fm.get("status", "")).strip():
            warnings.append("%s: status 为空" % rel(path))

    for path, fm in words.items():
        for target in link_targets_from_value(fm.get("cluster")):
            if target.casefold() not in cluster_stems:
                errors.append("%s: cluster 指向不存在的簇 [[%s]]" % (rel(path), target))
        for target in link_targets_from_value(fm.get("confuses_with")):
            if target.casefold() not in word_stems:
                errors.append("%s: confuses_with 指向不存在的词条 [[%s]]" % (rel(path), target))

    # 反向检查：簇 words 是否包含所有指向它的词条（只提示，不阻断）
    for cpath, fm in clusters.items():
        cstem = os.path.splitext(os.path.basename(cpath))[0].casefold()
        declared = {t.casefold() for t in link_targets_from_value(fm.get("words"))}
        for wpath, wfm in words.items():
            wstem = os.path.splitext(os.path.basename(wpath))[0].casefold()
            cl = {t.casefold() for t in link_targets_from_value(wfm.get("cluster"))}
            if cstem in cl and wstem not in declared:
                warnings.append("%s: 簇 words 未包含指向它的 [[%s]]" % (rel(cpath), wstem))

    # 输出
    print("易混词库体检 · %s" % ROOT)
    print("混淆簇: %d 篇 · 词条: %d 篇 · 暂存区待归类: %d 篇" % (len(clusters), len(words), len(staging)))
    print("错误: %d · 警告: %d" % (len(errors), len(warnings)))
    if errors:
        print("\n[错误]")
        for e in errors:
            print("  - " + e)
    if warnings:
        print("\n[警告]")
        for w in warnings:
            print("  - " + w)

    ranked = sorted(
        ((int(fm.get("lapses") or 0), os.path.splitext(os.path.basename(p))[0]) for p, fm in clusters.items()),
        key=lambda x: (-x[0], x[1]),
    )
    print("\n按 lapses 排序（优先复习）:")
    for n, name in ranked[:5]:
        print("  %2d  %s" % (n, name))

    if errors:
        print("\n未通过，请先修复错误。")
        return 1
    print("\n通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
