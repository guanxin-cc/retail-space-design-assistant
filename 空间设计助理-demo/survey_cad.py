"""Create a simple, editable survey drawing and a browser-ready SVG preview."""
from __future__ import annotations

import html
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent

SIDES = {'north': '北墙', 'south': '南墙', 'east': '东墙', 'west': '西墙'}


def _number(value, label, minimum=0, maximum=100000):
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(f'{label}请填写有效数字')
    if not minimum <= result <= maximum:
        raise ValueError(f'{label}需在 {minimum:g}–{maximum:g} mm 之间')
    return result


def _clean(payload):
    width = _number(payload.get('width'), '场地开间', 1000)
    depth = _number(payload.get('depth'), '场地进深', 1000)
    height = _number(payload.get('height'), '空间净高', 1800, 15000)
    thickness = _number(payload.get('wallThickness', 200), '墙体厚度', 50, 1000)
    openings = []
    entrance = payload.get('entrance') or {}
    if entrance.get('width'):
        openings.append({**entrance, 'kind': 'door', 'label': '主入口'})
    for item in payload.get('openings') or []:
        openings.append({**item, 'label': item.get('label') or ('门洞' if item.get('kind') == 'door' else '窗洞')})
    for opening in openings:
        side = opening.get('side')
        if side not in SIDES:
            raise ValueError('门窗所在墙面无效')
        wall_length = width if side in ('north', 'south') else depth
        offset = _number(opening.get('offset', 0), '门窗距墙端位置')
        span = _number(opening.get('width'), '门窗宽度', 100, wall_length)
        opening_height = _number(opening.get('height'), '门窗高度', 100, height)
        sill = 0 if opening.get('kind') == 'door' else _number(opening.get('sill', 900), '窗台高度')
        if offset + span > wall_length:
            raise ValueError(f'{SIDES[side]}的“{opening["label"]}”超出墙长，请检查起点和宽度')
        if sill + opening_height > height:
            raise ValueError(f'{SIDES[side]}的“{opening["label"]}”高度超过空间净高')
        opening.update(offset=offset, width=span, height=opening_height, sill=sill)
    columns = []
    for item in payload.get('columns') or []:
        x = _number(item.get('x'), '柱距西侧墙位置')
        y = _number(item.get('y'), '柱距南侧墙位置')
        col_w = _number(item.get('width'), '柱宽', 50, width)
        col_d = _number(item.get('depth'), '柱深', 50, depth)
        if x + col_w > width or y + col_d > depth:
            raise ValueError('柱位尺寸超出场地范围，请复核定位尺寸')
        columns.append({'x': x, 'y': y, 'width': col_w, 'depth': col_d})
    return {
        'name': str(payload.get('projectName') or '测绘场地').strip()[:80],
        'width': width, 'depth': depth, 'height': height, 'wallThickness': thickness,
        'openings': openings, 'columns': columns,
    }


def _dxf(data, destination):
    entities = []

    def pair(code, value):
        entities.extend((str(code), str(value)))

    def num(value):
        return f'{float(value):.6f}'.rstrip('0').rstrip('.') or '0'

    class ModelSpace:
        def add_line(self, a, b, dxfattribs=None):
            layer = (dxfattribs or {}).get('layer', '墙体')
            handle = f'{0x100 + len(entities) // 2:X}'
            pair(0, 'LINE'); pair(5, handle); pair(100, 'AcDbEntity'); pair(8, layer)
            pair(100, 'AcDbLine'); pair(10, num(a[0])); pair(20, num(a[1])); pair(30, 0)
            pair(11, num(b[0])); pair(21, num(b[1])); pair(31, 0)

        def add_text(self, value, dxfattribs=None):
            attrs = dxfattribs or {}
            handle = f'{0x100 + len(entities) // 2:X}'
            value = str(value).replace('\r', ' ').replace('\n', ' ')
            pair(0, 'TEXT'); pair(5, handle); pair(100, 'AcDbEntity'); pair(8, attrs.get('layer', '标注'))
            pair(100, 'AcDbText'); pair(10, num(attrs['insert'][0])); pair(20, num(attrs['insert'][1])); pair(30, 0)
            pair(40, num(attrs.get('height', 160))); pair(1, value); pair(7, 'STANDARD'); pair(50, 0)

        def add_lwpolyline(self, points, dxfattribs=None):
            attrs = dxfattribs or {}
            handle = f'{0x100 + len(entities) // 2:X}'
            points = list(points)
            pair(0, 'LWPOLYLINE'); pair(5, handle); pair(100, 'AcDbEntity'); pair(8, attrs.get('layer', '柱'))
            pair(100, 'AcDbPolyline'); pair(90, len(points)); pair(70, 1 if attrs.get('closed') else 0)
            for x, y in points:
                pair(10, num(x)); pair(20, num(y))

    msp = ModelSpace()
    width, depth, height, thick = data['width'], data['depth'], data['height'], data['wallThickness']

    def line(a, b, layer='墙体'):
        msp.add_line(a, b, dxfattribs={'layer': layer})

    def text(value, x, y, size=160, layer='标注'):
        msp.add_text(str(value), dxfattribs={'insert': (x, y), 'height': size, 'layer': layer})

    # Plan: double-line perimeter, leaving measured gaps for openings.
    for side in SIDES:
        wall_len = width if side in ('north', 'south') else depth
        gaps = sorted((o['offset'], o['offset'] + o['width']) for o in data['openings'] if o['side'] == side)
        intervals, cursor = [], 0.0
        for start, end in gaps:
            if start > cursor: intervals.append((cursor, start))
            cursor = max(cursor, end)
        if cursor < wall_len: intervals.append((cursor, wall_len))
        for a, b in intervals:
            for delta in (-thick / 2, thick / 2):
                if side == 'south': line((a, delta), (b, delta))
                elif side == 'north': line((a, depth + delta), (b, depth + delta))
                elif side == 'west': line((delta, a), (delta, b))
                else: line((width + delta, a), (width + delta, b))
    for item in data['openings']:
        side, start, end = item['side'], item['offset'], item['offset'] + item['width']
        if side in ('north', 'south'):
            y = 0 if side == 'south' else depth
            line((start, y - thick / 2), (start, y + thick / 2), '门窗')
            line((end, y - thick / 2), (end, y + thick / 2), '门窗')
            if item['kind'] == 'window':
                line((start, y), (end, y), '门窗')
        else:
            x = 0 if side == 'west' else width
            line((x - thick / 2, start), (x + thick / 2, start), '门窗')
            line((x - thick / 2, end), (x + thick / 2, end), '门窗')
            if item['kind'] == 'window':
                line((x, start), (x, end), '门窗')
        if side in ('north', 'south'):
            text(item['label'], start, depth + 350 if side == 'north' else -500)
        elif side == 'west':
            text(item['label'], end + 100, start)
        else:
            text(item['label'], width + 350, start)
    for column in data['columns']:
        x, y, cw, cd = column['x'], column['y'], column['width'], column['depth']
        msp.add_lwpolyline([(x, y), (x + cw, y), (x + cw, y + cd), (x, y + cd), (x, y)], dxfattribs={'layer': '柱', 'closed': True})
    text('平面图', 0, depth + 800, 240, '图签')
    text(f'{data["name"]}  |  开间 {width:g}  进深 {depth:g}  净高 {height:g} mm', 0, depth + 500)
    # Overall dimension guides, with values in millimetres.
    line((0, -thick - 400), (width, -thick - 400), '标注')
    line((0, -thick - 520), (0, -thick - 280), '标注'); line((width, -thick - 520), (width, -thick - 280), '标注')
    text(f'{width:g}', width / 2 - 100, -thick - 350, 140)
    line((-thick - 400, 0), (-thick - 400, depth), '标注')
    line((-thick - 520, 0), (-thick - 280, 0), '标注'); line((-thick - 520, depth), (-thick - 280, depth), '标注')
    text(f'{depth:g}', -thick - 900, depth / 2, 140)

    # Four simple wall elevations, at true millimetre scale in model space.
    elevations = [
        ('南立面', 'south', 0, -depth - 3000, width),
        ('北立面', 'north', width + 2500, -depth - 3000, width),
        ('西立面', 'west', 0, -depth - height - 5500, depth),
        ('东立面', 'east', depth + 2500, -depth - height - 5500, depth),
    ]
    for label, side, ox, oy, span in elevations:
        line((ox, oy), (ox + span, oy)); line((ox, oy + height), (ox + span, oy + height))
        line((ox, oy), (ox, oy + height)); line((ox + span, oy), (ox + span, oy + height))
        for item in data['openings']:
            if item['side'] != side: continue
            x1, x2 = ox + item['offset'], ox + item['offset'] + item['width']
            y1, y2 = oy + item['sill'], oy + item['sill'] + item['height']
            line((x1, y1), (x2, y1), '门窗'); line((x2, y1), (x2, y2), '门窗')
            line((x2, y2), (x1, y2), '门窗'); line((x1, y2), (x1, y1), '门窗')
            if item['kind'] == 'window': line((x1, (y1 + y2) / 2), (x2, (y1 + y2) / 2), '门窗')
        text(label, ox, oy + height + 400, 220, '图签')
        text(f'{span:g} × {height:g} mm', ox, oy - 300, 140)
    def section(name, content):
        return ['0', 'SECTION', '2', name, *content, '0', 'ENDSEC']

    tables = ['0', 'TABLE', '2', 'LTYPE', '70', '1', '0', 'LTYPE', '2', 'CONTINUOUS', '70', '0', '3', 'Solid line', '72', '65', '73', '0', '40', '0.0', '0', 'ENDTAB']
    layers = [('0', 7), ('墙体', 7), ('门窗', 3), ('柱', 1), ('标注', 4), ('图签', 2)]
    tables.extend(['0', 'TABLE', '2', 'LAYER', '70', str(len(layers))])
    for index, (name, color) in enumerate(layers, start=1):
        tables.extend(['0', 'LAYER', '5', f'{index:X}', '100', 'AcDbSymbolTableRecord', '100', 'AcDbLayerTableRecord', '2', name, '70', '0', '62', str(color), '6', 'CONTINUOUS'])
    tables.extend(['0', 'ENDTAB'])
    tables.extend(['0', 'TABLE', '2', 'STYLE', '70', '1', '0', 'STYLE', '5', '10', '100', 'AcDbSymbolTableRecord', '100', 'AcDbTextStyleTableRecord', '2', 'STANDARD', '70', '0', '40', '0.0', '41', '1.0', '50', '0.0', '71', '0', '42', '2.5', '3', 'txt', '4', '', '0', 'ENDTAB'])
    tables.extend(['0', 'TABLE', '2', 'BLOCK_RECORD', '70', '2', '0', 'BLOCK_RECORD', '5', '1F', '100', 'AcDbSymbolTableRecord', '100', 'AcDbBlockTableRecord', '2', '*Model_Space', '70', '0', '0', 'BLOCK_RECORD', '5', '1B', '100', 'AcDbSymbolTableRecord', '100', 'AcDbBlockTableRecord', '2', '*Paper_Space', '70', '0', '0', 'ENDTAB'])
    blocks = [
        '0', 'BLOCK', '5', '20', '330', '1F', '100', 'AcDbEntity', '8', '0', '100', 'AcDbBlockBegin', '2', '*Model_Space', '70', '0', '10', '0.0', '20', '0.0', '30', '0.0', '3', '*Model_Space', '1', '',
        '0', 'ENDBLK', '5', '21', '330', '1F', '100', 'AcDbEntity', '8', '0', '100', 'AcDbBlockEnd',
        '0', 'BLOCK', '5', '22', '330', '1B', '100', 'AcDbEntity', '8', '0', '100', 'AcDbBlockBegin', '2', '*Paper_Space', '70', '0', '10', '0.0', '20', '0.0', '30', '0.0', '3', '*Paper_Space', '1', '',
        '0', 'ENDBLK', '5', '23', '330', '1B', '100', 'AcDbEntity', '8', '0', '100', 'AcDbBlockEnd',
    ]
    header = ['0', 'SECTION', '2', 'HEADER', '9', '$ACADVER', '1', 'AC1027', '9', '$DWGCODEPAGE', '3', 'UTF-8', '9', '$INSUNITS', '70', '4', '9', '$MEASUREMENT', '70', '1', '9', '$HANDSEED', '5', 'FFFF', '0', 'ENDSEC']
    output = [*header, *section('TABLES', tables), *section('BLOCKS', blocks), *section('ENTITIES', entities), '0', 'EOF']
    destination.write_text('\n'.join(output) + '\n', encoding='utf-8')


def _svg(data, destination):
    W, H = 1600, 1500
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
             '<rect width="100%" height="100%" fill="#fffefa"/>',
             '<style>text{font-family:"Microsoft YaHei", "Noto Sans CJK SC",sans-serif;fill:#17231f}.title{font-size:25px;font-weight:700}.label{font-size:16px;font-weight:600}.dim{font-size:12px;fill:#526159}.line{stroke:#17231f;stroke-width:2.4;fill:none;vector-effect:non-scaling-stroke}.thin{stroke:#6c8175;stroke-width:1;fill:none;vector-effect:non-scaling-stroke}.opening{stroke:#3f8067;stroke-width:2;fill:#edf4e9;vector-effect:non-scaling-stroke}.column{stroke:#a24e37;stroke-width:2;fill:#f6e9e3;vector-effect:non-scaling-stroke}.elevation-opening{stroke:#26352e;stroke-width:1.6;fill:#fffefa;vector-effect:non-scaling-stroke}.elevation-window{stroke:#526159;stroke-width:1.6;fill:#fffefa;vector-effect:non-scaling-stroke}.dimension{stroke:#69766f;stroke-width:1;fill:none;vector-effect:non-scaling-stroke}.sheet{stroke:#dce1d9;stroke-width:1;fill:none}</style>',
             f'<text x="55" y="48" class="title">{html.escape(data["name"])} &#8226; &#27979;&#32472;&#22270;&#32440;&#39044;&#35272;</text>',
             f'<text x="55" y="74" class="dim">&#30697;&#24418;&#31354;&#38388;&#33609;&#22270;&#12288;&#24320;&#38388; {data["width"]:g} mm&#12288;&#36827;&#28145; {data["depth"]:g} mm&#12288;&#20928;&#39640; {data["height"]:g} mm</text>']
    width, depth, height, thick = data['width'], data['depth'], data['height'], data['wallThickness']

    def group_transform(x, y, scale):
        return f'<g transform="translate({x:.2f},{y:.2f}) scale({scale:.5f},-{scale:.5f})">'

    def plan_lines(scale, origin_x, origin_y):
        lines = []
        for side in SIDES:
            span = width if side in ('north', 'south') else depth
            intervals, cursor = [], 0.0
            gaps = sorted((o['offset'], o['offset'] + o['width']) for o in data['openings'] if o['side'] == side)
            for a, b in gaps:
                if a > cursor: intervals.append((cursor, a))
                cursor = max(cursor, b)
            if cursor < span: intervals.append((cursor, span))
            for a, b in intervals:
                for delta in (-thick / 2, thick / 2):
                    if side == 'south': lines.append(f'<line class="line" x1="{a}" y1="{delta}" x2="{b}" y2="{delta}"/>')
                    elif side == 'north': lines.append(f'<line class="line" x1="{a}" y1="{depth+delta}" x2="{b}" y2="{depth+delta}"/>')
                    elif side == 'west': lines.append(f'<line class="line" x1="{delta}" y1="{a}" x2="{delta}" y2="{b}"/>')
                    else: lines.append(f'<line class="line" x1="{width+delta}" y1="{a}" x2="{width+delta}" y2="{b}"/>')
        for item in data['openings']:
            a, b, side = item['offset'], item['offset'] + item['width'], item['side']
            if side in ('north', 'south'):
                y = depth if side == 'north' else 0
                lines.append(f'<line class="opening" x1="{a}" y1="{y}" x2="{b}" y2="{y}"/>')
            else:
                x = width if side == 'east' else 0
                lines.append(f'<line class="opening" x1="{x}" y1="{a}" x2="{x}" y2="{b}"/>')
        for col in data['columns']:
            lines.append(f'<rect class="column" x="{col["x"]}" y="{col["y"]}" width="{col["width"]}" height="{col["depth"]}"/>')
        return ''.join(lines)

    plan_scale = min(1120 / width, 335 / depth)
    plan_x, plan_y = 240, 525
    parts.append('<text x="55" y="115" class="label">01 &#24179;&#38754;&#22270; / &#22681;&#20307;&#12289;&#38376;&#31383;&#12289;&#26609;&#20301;</text>')
    parts.append(group_transform(plan_x, plan_y, plan_scale) + plan_lines(plan_scale, plan_x, plan_y) + '</g>')
    # A marks the main entrance wall; subsequent letters proceed clockwise.
    clockwise = ['north', 'east', 'south', 'west']
    entrance_side = next((o['side'] for o in data['openings'] if o.get('kind') == 'door'), 'south')
    start_index = clockwise.index(entrance_side)
    side_labels = {clockwise[(start_index + i) % 4]: chr(ord('A') + i) for i in range(4)}
    left, right = plan_x, plan_x + width * plan_scale
    top, bottom = plan_y - depth * plan_scale, plan_y
    mid_x, mid_y = (left + right) / 2, (top + bottom) / 2
    parts.extend([
        f'<text x="{mid_x:g}" y="{top+18:g}" class="label" text-anchor="middle">{side_labels["north"]}</text>',
        f'<text x="{right-8:g}" y="{mid_y:g}" class="label" text-anchor="end" dominant-baseline="middle">{side_labels["east"]}</text>',
        f'<text x="{mid_x:g}" y="{bottom-8:g}" class="label" text-anchor="middle">{side_labels["south"]}</text>',
        f'<text x="{left+8:g}" y="{mid_y:g}" class="label" dominant-baseline="middle">{side_labels["west"]}</text>',
    ])
    # Repeated overall dimensions make the rectangular envelope unambiguous.
    dim_y_top, dim_y_bottom = top - 30, bottom + 27
    dim_x_left, dim_x_right = left - 28, right + 28
    parts.extend([
        f'<line class="dimension" x1="{left:g}" y1="{dim_y_top:g}" x2="{right:g}" y2="{dim_y_top:g}"/>',
        f'<line class="dimension" x1="{left:g}" y1="{dim_y_bottom:g}" x2="{right:g}" y2="{dim_y_bottom:g}"/>',
        f'<line class="dimension" x1="{dim_x_left:g}" y1="{top:g}" x2="{dim_x_left:g}" y2="{bottom:g}"/>',
        f'<line class="dimension" x1="{dim_x_right:g}" y1="{top:g}" x2="{dim_x_right:g}" y2="{bottom:g}"/>',
        f'<text x="{mid_x:g}" y="{dim_y_top-5:g}" class="dim" text-anchor="middle">{width:g} mm</text>',
        f'<text x="{mid_x:g}" y="{dim_y_bottom+17:g}" class="dim" text-anchor="middle">{width:g} mm</text>',
        f'<text x="{dim_x_left-8:g}" y="{mid_y:g}" class="dim" text-anchor="middle" transform="rotate(-90 {dim_x_left-8:g} {mid_y:g})">{depth:g} mm</text>',
        f'<text x="{dim_x_right+8:g}" y="{mid_y:g}" class="dim" text-anchor="middle" transform="rotate(90 {dim_x_right+8:g} {mid_y:g})">{depth:g} mm</text>',
    ])
    parts.append('<line x1="55" y1="610" x2="1545" y2="610" class="sheet"/>')

    elevation_specs = [('south', '&#21335;&#31435;&#38754;', 55, 900), ('north', '&#21271;&#31435;&#38754;', 825, 900),
                       ('west', '&#35199;&#31435;&#38754;', 55, 1270), ('east', '&#19996;&#31435;&#38754;', 825, 1270)]
    cell_w, base_y = 700, 0
    for side, label, px, ground_y in elevation_specs:
        span = width if side in ('north', 'south') else depth
        scale = min((cell_w - 75) / span, 205 / height)
        oy = ground_y - 28
        parts.append(f'<text x="{px}" y="{ground_y-255}" class="label">{label}</text>')
        parts.append(group_transform(px + 24, oy, scale))
        parts.append(f'<rect class="line" x="0" y="0" width="{span}" height="{height}"/>')
        for item in data['openings']:
            if item['side'] != side: continue
            opening_class = 'elevation-opening' if item['kind'] == 'door' else 'elevation-window'
            parts.append(f'<rect class="{opening_class}" x="{item["offset"]}" y="{item["sill"]}" width="{item["width"]}" height="{item["height"]}"/>')
        parts.append('</g>')
        parts.append(f'<text x="{px+24}" y="{ground_y-10}" class="dim">{span:g} x {height:g} mm</text>')
    parts.append('<text x="55" y="1460" class="dim">&#22270;&#32440;&#20026;&#22522;&#20110;&#20154;&#24037;&#27979;&#32472;&#36755;&#20837;&#29983;&#25104;&#30340;&#32467;&#26500;&#24213;&#31295;&#65307;&#38750;&#30697;&#24418;&#36718;&#24275;&#12289;&#26753;&#20301;&#21450;&#29616;&#22330;&#24046;&#24322;&#35831;&#30001;&#35774;&#35745;&#24072;&#22797;&#26680;&#12290;</text>')
    parts.append('</svg>')
    destination.write_text('\n'.join(parts), encoding='utf-8')


def generate_survey_outputs(payload, output_dir):
    data = _clean(payload)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    file_id = uuid.uuid4().hex
    dxf_path = output_dir / f'{file_id}.dxf'
    svg_path = output_dir / f'{file_id}.svg'
    _dxf(data, dxf_path)
    _svg(data, svg_path)
    return {
        'name': data['name'],
        'preview_url': f'/generated_drawings/{file_id}.svg',
        'dxf_url': f'/generated_drawings/{file_id}.dxf',
        'dimensions': {'width': data['width'], 'depth': data['depth'], 'height': data['height']},
        'opening_count': len(data['openings']), 'column_count': len(data['columns']),
    }
