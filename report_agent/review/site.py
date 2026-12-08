"""Build an authenticated review site's static files from explicit private inputs.

This is an offline publisher: it neither generates business data nor renders CPTs.
Screenshots must be supplied with their own provenance by the release owner.
"""
import hashlib
from html import escape
import json
from pathlib import Path, PurePosixPath
import re
import shutil

ASSETS = Path(__file__).with_name('assets')


def _slug(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,79}', value):
        raise ValueError('Use a stable lowercase identifier')
    return value


def _text(value):
    if not isinstance(value, str):
        raise ValueError('Display values must be plain text')
    return escape(value, quote=True)


def _question_html(value):
    """Render limited question formatting after escaping all source HTML."""
    value = _text(value)
    value = re.sub(r'\*\*\s*(.+?)\s*\*\*', lambda m: '<strong>' + m[1].strip() + '</strong>', value)
    value = re.sub(r'`([^`\n]+)`', r'<code>\1</code>', value)
    return value.replace('\n', '<br>')


def _file(root, name, suffixes):
    if not isinstance(name, str) or Path(name).is_absolute() or '..' in Path(name).parts:
        raise ValueError('Input file must remain inside the configuration directory')
    source = (root / name).resolve()
    if not source.is_relative_to(root) or not source.is_file() or source.suffix.lower() not in suffixes:
        raise ValueError('Missing or unsupported private input file')
    return source


def _question(question):
    required = ('title', 'current', 'finance', 'it', 'locations')
    if not isinstance(question, dict) or any(key not in question for key in required):
        raise ValueError('Question requires title/current/finance/it/locations')
    if not isinstance(question['locations'], list):
        raise ValueError('Question locations must be a list of plain text')
    for key in required[:-1]:
        _text(question[key])
    for location in question['locations']:
        _text(location)
    normalized = {key: question[key] for key in required}
    revision = hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return normalized, revision


def build_review_site(config_path, output):
    """Create a NEW release directory; never update a production opinion store."""
    config_path, output = Path(config_path).resolve(), Path(output).resolve()
    if output.exists():
        raise ValueError('Refusing to overwrite an existing site or review store')
    config = json.loads(config_path.read_text(encoding='utf-8-sig'))
    root = config_path.parent
    key = _slug(config['candidate_key'])
    if key == 'original-live':
        raise ValueError('original-live is reserved for the legacy review protocol')
    title, as_of = _text(config['title']), _text(config['as_of'])
    candidate = _file(root, config['candidate_cpt'], {'.cpt'})
    sha = hashlib.sha256(candidate.read_bytes()).hexdigest()
    if config.get('candidate_sha256', sha) != sha:
        raise ValueError('Candidate fingerprint does not match the configured file')
    native = config.get('native_template')
    native_parameters = config.get('native_parameters', {})
    if not isinstance(native_parameters, dict) or set(native_parameters) & {'viewlet', 'op'} or any(
            not isinstance(k, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k)
            or not isinstance(v, (str, int, float, bool)) for k, v in native_parameters.items()):
        raise ValueError('Native parameters must be an explicit scalar mapping')
    if native is not None:
        if (not isinstance(native, str) or not native.endswith('.cpt') or '\\' in native
                or native.startswith('/') or '..' in PurePosixPath(native).parts
                or any(c in native for c in ('?', '#', ':', '\n', '\r'))):
            raise ValueError('Native template must be a relative FineReport CPT path')
    questions = {_slug(qid): _question(question) for qid, question in config['questions'].items()}
    reports, used, report_ids = [], set(), set()
    for report in config['reports']:
        rid = _slug(report['id'])
        if rid in report_ids:
            raise ValueError('Duplicate report identifier')
        report_ids.add(rid)
        ids = report['question_ids']
        if not isinstance(ids, list) or len(set(ids)) != len(ids) or any(q not in questions for q in ids):
            raise ValueError('Unknown or repeated question within report')
        used.update(ids)
        image = (None if report.get('preview_status') == 'pending' and not report.get('screenshot')
                 else _file(root, report['screenshot'], {'.png', '.jpg', '.jpeg', '.webp'}))
        reports.append((rid, _text(report['title']), image, ids))
    if not reports or used != set(questions):
        raise ValueError('All questions must be attached to at least one report')
    attachments = [(_text(item['label']), _file(root, item['path'], {'.cpt', '.zip', '.txt', '.md', '.pdf'}))
                   for item in config.get('attachments', [])]
    implementation=''
    if config.get('feedback_implementation'):
        from .feedback_resolution import STATUSES
        labels={'applied':'已修改并附核验','engineering_pending':'项目组继续处理，无需重复答复',
                'clarification':'需要新的具体业务决定','superseded':'已有后续明确指导'}
        rows=[]
        for item in config['feedback_implementation']:
            if item.get('status') not in STATUSES:raise ValueError('Invalid feedback implementation status')
            rows.append('<article><h3>'+_text(labels[item['status']])+'</h3><p>一审要求：'+_question_html(item['instruction'])+
                        '</p><p>修改与结果：'+_question_html(item['note'])+'</p><small>来源：'+_text(item['feedback_ref'])+'</small></article>')
        implementation='<section id="feedback-implementation"><details><summary>展开一审意见落实记录（已收到的要求不重复提问）</summary>'+''.join(rows)+'</details></section>'
    output.mkdir(parents=True)
    site = output / key
    site.mkdir()
    shutil.copy2(candidate, site / 'candidate.cpt')
    for name in ('question_answers.js', 'whole_report.js', 'review_ui.js', 'review.css'):
        shutil.copy2(ASSETS / name, site / name)
    links = ['<a class="button" download href="candidate.cpt">下载报表文件（CPT）</a>']
    for index, (label, path) in enumerate(attachments, 1):
        name = f'attachment-{index}{path.suffix.lower()}'
        shutil.copy2(path, site/name)
        links.append(f'<a class="button secondary" download href="{name}">{label}</a>')
    live = ''
    if native:
        live = '<section id="live-report-entry"><h2>实时查看报表</h2><a class="button" href="/live-report" target="_blank" rel="noopener">打开 FineReport 实时报表</a><p>该入口需要独立的 FineReport 服务、只读数据连接和有效工程许可。打不开时，可以继续审核下方截图。</p></section>'
    page = [f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title><link rel="stylesheet" href="review.css"></head><body><main data-candidate-key="{key}" data-candidate-sha="{sha}">',
            f'<header><h1>{title}</h1><p>先看完整报表，再答复预设问题；页面最下方可独立提交整份报表审核结论。重复问题只需回答一次。</p><div class="actions">'+''.join(links)+'</div><nav><a href="#reports">看报表和问题</a><a href="#answer-identity">填写姓名与角色</a><a href="#whole-report-review">填写整份报表结论</a><a href="#software-download">下载软件／怎么打开</a></nav></header>', live,
            '<section id="answer-identity"><h2>答复身份</h2><label>角色 <select id="answer-role"><option value="finance">财务</option><option value="it">IT／数据人员</option></select></label><label>姓名 <input id="answer-reviewer" maxlength="120" autocomplete="name"></label><p id="answer-role-status" role="status"></p><p>每题单独提交；收到服务端记录编号后表示保存成功，刷新后可回看。</p></section>',
            f'<section id="reports"><h2>子表截图与待确认问题</h2><p>截图参数日期：{as_of}。这是已生成图片，不是实时查询；能显示不代表业务迁移已通过。</p><nav>']
    page.extend(f'<a href="#report-{rid}">{name}</a>' for rid, name, _, _ in reports)
    page.append('</nav></section>')
    owners = {}
    for index, (rid, name, image, ids) in enumerate(reports, 1):
        page.append(f'<section id="report-{rid}"><h2>{index}. {name}</h2>')
        if image is None:
            page.append('<p class="preview-pending">本页原生预览尚未完成，不展示旧图或加载页。可下载完整CPT查看；下方问题仍可单独答复。</p>')
        else:
            image_name = f'page-{index}{image.suffix.lower()}'
            shutil.copy2(image, site/image_name)
            page.append(f'<p>截图日期：{as_of}</p><a href="{image_name}" target="_blank" rel="noopener"><img loading="lazy" src="{image_name}" alt="{name}：已生成报表截图"></a>')
        page.append('<h3>本张表需要确认的问题</h3>')
        if not ids:
            page.append('<p>本张表暂未列出额外问题；不等于已经获得人工批准。</p>')
        for qid in ids:
            question, revision = questions[qid]
            heading = _text(question['title'])
            if qid in owners:
                page.append(f'<p class="question-reference">{heading}：<a href="#answer-{qid}">上方第 {owners[qid]} 张表已列出此问题</a>，无需重复回答。</p>')
                continue
            owners[qid] = index
            page.append(f'<details class="report-question" id="answer-{qid}"><summary>{heading}</summary>')
            for label, field in [('目前情况', 'current'), ('请财务确认', 'finance'), ('请 IT 核实／提供', 'it')]:
                page.append(f'<p><strong>{label}：</strong>{_question_html(question[field])}</p>')
            page.append('<details><summary>涉及的数据位置（给 IT 查找）</summary>')
            page.extend(f'<p>{_question_html(location)}</p>' for location in question['locations'])
            page.append(f'</details><form class="question-answer" data-question-id="{qid}" data-question-revision="{revision}"><label for="text-{qid}">本题答复（不确定时可写需要什么说明）</label><textarea id="text-{qid}" name="answer" required maxlength="12000" rows="4"></textarea><button type="submit">仅提交这一题的答复</button><p class="answer-message" role="status"></p><h4>本题已保存的答复</h4><div class="answer-history" aria-live="polite"></div></form></details>')
        page.append('</section>')
    page.append(implementation)
    page.append('<section id="software-download"><h2>需要在本机打开 CPT？</h2><details><summary>展开软件下载和打开说明</summary><p><a href="https://www.finereport.com/product/download" target="_blank" rel="noopener">下载 FineReport 设计器（官网）</a></p><p>本站下载的是报表模板，不是软件安装包或数据库备份。安装设计器后打开 CPT；需要实际取数时，由 IT 配置公司网络和只读数据连接。安装设计器不等于给服务器取得工程许可。</p></details></section>')
    page.append('''<section id="whole-report-review"><h2>整份报表最终审核</h2><p>请自行查看本轮 CPT 的全部子表；除了上面列出的已知问题，也请检查是否还有其他遗漏或错误。</p><form id="whole-report-form"><label>本次审核身份 <select id="whole-role"><option value="finance">财务</option><option value="it">IT／数据人员</option></select></label><label>姓名 <input id="whole-name" required maxlength="120" autocomplete="name"></label><label>这份报表是否可以确认为完全正确？<select id="whole-conclusion" required><option value="">请选择结论</option><option value="确认完全正确">确认整份报表完全正确</option><option value="仍有问题">仍有问题，不能确认</option></select></label><label>剩余问题或理由（选择仍有问题时必填；请写明子表、位置及期望结果）<textarea id="whole-notes" rows="5" maxlength="12000"></textarea></label><label><input type="checkbox" id="whole-examined">我已查看本轮 CPT 的全部子表，确认以上结论。</label><button type="submit">提交我的整份报表审核结论</button><p id="whole-message" role="status"></p></form><p>财务和 IT 分别提交、分别保存；本次结论不替另一角色作判断，逐题答复也不等于整体验收。</p><h3>已保存的财务结论</h3><div id="whole-history-finance" class="answer-history"></div><h3>已保存的 IT 结论</h3><div id="whole-history-it" class="answer-history"></div></section><script src="review_ui.js"></script><script src="question_answers.js"></script><script src="whole_report.js"></script></main></body></html>''')
    (site/'index.html').write_text(''.join(page), encoding='utf8')
    index = f'<!doctype html><meta charset="utf-8"><a href="/{key}/index.html">进入审核</a><script>location.replace("/{key}/index.html"+location.search+location.hash)</script>'
    (output/'index.html').write_text(index, encoding='utf8')
    for name, value in {'manifest.json': {key: sha}, 'review-candidates.json': {key: {'cpt_sha256': sha, 'cpt_file': f'{key}/candidate.cpt', 'whole_report_review': True}},
                        'delivery-scope.json': {'current_cpt_sha256': sha, 'formal_review_paused': True},
                        'review-questions.json': {key: {qid: revision for qid, (_, revision) in questions.items()}}}.items():
        (output/name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')
    result = {'format': 'evoquery.review-site.v1', 'title': config['title'], 'candidate_key': key, 'candidate_sha256': sha,
              'native_template': native, 'native_parameters': native_parameters, 'as_of': config['as_of'],
              'reports': len(reports), 'questions': len(questions),
              'business_validation': 'not_performed', 'human_approval': False,
              'files': {p.relative_to(output).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in sorted(output.rglob('*')) if p.is_file()}}
    (output/'build-manifest.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
    return result
