"""Five quota windows per screen. Shared by the embedded and host scenes."""


def add_quota(home, element, label, vis, pager):
    mint, white, dim = '#83F5D1', '#F4F3FF', '#B5BADA'
    root = element('container', 0, 0, 480, 480, home, bg_color='#0F1426', **vis('quota'))
    element('container', 38, 41, 30, 8, root, bg_color='#394261', radius=4)
    element('container', 38, 41, 18, 8, root, bg_color=mint, radius=4)
    element('container', 59, 36, 3, 18, root, bg_color=white, radius=1)
    label(root, 82, 22, 166, 46, 21, 'AI 订阅额度', white)
    label(root, 247, 23, 121, 44, 18, ' ', mint, 'right', 'quota_time',
          font_charset=' 0123456789:更新')
    label(root, 26, 191, 428, 60, 24, '正在读取额度', white, 'center', 'quota_wait',
          font_charset=' 正在读取额度暂无同步数据请更新Bridge服务稍后自动重试')
    for i in range(5):
        row = element('container', 32, 76 + 68*i, 416, 62, root,
                      bg_color='#1B2340', radius=14, **vis(f'quota_row_{i}'))
        label(row, 14, 0, 236, 31, 19, ' ', white, 'left', f'quota_name_{i}',
              font_charset=' 0123456789h()CodexGeminiAntigravityGrokDeepSeek周日天月余额')
        label(row, 254, 1, 148, 30, 17, ' ', dim, 'right', f'quota_reset_{i}',
              font_charset=' 0123456789天小时分钟后重置时间未知即将无固定周期等待更新')
        label(row, 14, 28, 204, 32, 20, ' ', white, 'left', f'quota_value_{i}',
              font='fonts/DejaVuSans-Bold.ttf', font_charset=' 0123456789%.¥$-')
        label(row, 294, 28, 108, 32, 17, ' ', dim, 'right', f'quota_status_{i}',
              font_charset=' 消耗偏快低且正常已尽剩余额度可用暂未同步延迟')
        track = element('container', 82, 32, 208, 24, row, **vis(f'quota_track_{i}'))
        for name, color in [('bar', mint), ('hot', '#FF996E')]:
            group = track if name == 'bar' else element(
                'container', 0, 0, 208, 24, track, **vis(f'quota_alert_{i}'))
            key = f'quota_{name}_{i}'
            element('progress', 4, 7, 200, 10, group, value=0, min=0, max=100, vertical=False,
                    bg_color='#394261', fg_color=color, radius=5, name=key, bind=key)
        # Position is local to the track. The center maps exactly to 4 + 2*pct.
        x = dict(property='x', default=2, min=2, max=202)
        y = dict(property='y', default=2, min=1, max=3)
        marker = element('container', x, y, 4, 20, track, bg_color='#0F1426', radius=2,
                         **vis(f'quota_mark_{i}'))
        element('container', 1, 0, 2, 20, marker, bg_color='#FFFFFF', radius=1)
    label(root, 22, 413, 436, 39, 17, ' ', dim, 'center', 'quota_hint',
          font_charset=' 0123456789/ · 竖线为周期剩余时间占比低于消耗偏快上下滑动')
    pager(root, 'quota_page', 2)
