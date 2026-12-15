"""AI work center scene. Hit rectangles match team_view.c."""


def add_center(home, element, label, vis, pager):
    ink, white, dim = '#0F1426', '#F4F3FF', '#B5BADA'
    mint, peach, lavender = '#83F5D1', '#FFCDAD', '#C1B6FF'
    numerals = ' 0123456789+:/ · -'
    sources = 'Codex Grok Bot Hermes T3 Code Gemini Muse DeepSeek Antigravity'
    tags = '待授权待输入已中断失败未读新完成运行已打开未启动空闲未知待处理查看'
    timing = '刚刚分钟前小时天'
    title_font = dict(font_charset_file='fonts/reply.txt')
    team = element('container', 0, 0, 480, 480, home, bg_color=ink, **vis('team'))
    for i, color in enumerate((mint, peach, lavender, '#95D4FF')):
        element('container', 35 + 9*i, 39, 12, 12, team, bg_color=color, radius=6)
    label(team, 84, 20, 178, 49, 24, 'AI 工作中心', white)
    label(team, 258, 23, 110, 44, 18, ' ', mint, 'right', 'team_time',
          font_charset=numerals + '更新正在未')

    # The navigation strip becomes a back target inside a source or task.
    tabs = element('container', 30, 76, 420, 46, team, bg_color='#1B2340',
                   radius=15, **vis('team_tabs', False))
    for i, (title, color, active) in enumerate((
            ('待处理', peach, '#523A3C'), ('待查看', mint, '#184347'),
            ('全部助手', lavender, '#373460'))):
        item = element('container', 140*i, 0, 140, 46, tabs)
        element('container', 0, 0, 140, 46, item, bg_color=active, radius=15,
                **vis('team_pick_' + str(i)))
        label(item, 0, 0, 140, 46, 20, ' ', color, 'center', 'team_tab_' + str(i),
              font_charset=numerals + title)
    back = element('container', 30, 76, 420, 46, team, **vis('team_back'))
    element('container', 0, 0, 102, 46, back, bg_color='#2A3353', radius=15)
    label(back, 0, 0, 102, 46, 20, '← 返回', white, 'center')
    label(back, 114, 0, 300, 46, 20, ' ', lavender, 'right', 'team_source',
          font_charset=numerals + sources + '任务详情')

    for i in range(4):
        suffix = '_' + str(i)
        row = element('container', 30, 132 + 66*i, 420, 61, team,
                      bg_color='#1B2340', radius=14, **vis('team_row' + suffix))
        label(row, 16, 0, 276, 34, 24, ' ', white, 'left', 'team_title' + suffix, **title_font)
        label(row, 17, 32, 275, 26, 17, ' ', dim, 'left', 'team_meta' + suffix,
              font_charset=numerals + sources + timing +
              '本机远端任务状态未接入暂不可用待处理查看运行中已打开启动无记录')
        element('container', 296, 13, 112, 35, row, bg_color='#1B4149', radius=12)
        element('container', 296, 13, 112, 35, row, bg_color='#54373D', radius=12,
                **vis('team_alert' + suffix))
        label(row, 296, 13, 112, 35, 18, ' ', white, 'center', 'team_status' + suffix,
              font_charset=numerals + tags)

    label(team, 28, 209, 424, 48, 24, ' ', white, 'center', 'team_empty', **title_font)
    label(team, 28, 255, 424, 40, 18, ' ', dim, 'center', 'team_hint',
          font_charset=numerals + '请检查连接稍后自动重试仅统计已接入来源应用打开未启动任务状态不可用'
          '可在原助手查看全部记录点按无需处理')

    card = element('container', 30, 132, 420, 259, team, bg_color='#1B2340',
                   radius=22, **vis('team_card'))
    label(card, 20, 11, 210, 40, 20, ' ', peach, 'left', 'team_category',
          font_charset=tags + '任务已等待')
    label(card, 218, 11, 182, 40, 18, ' ', dim, 'right', 'team_age',
          font_charset=numerals + timing)
    for i in range(3):
        label(card, 20, 58+39*i, 380, 39, 24, ' ', white, 'left',
              'team_line_' + str(i), **title_font)
    element('container', 20, 190, 380, 1, card, bg_color='#343F63')
    label(card, 20, 198, 380, 48, 18, ' ', mint, 'left', 'team_next',
          font_charset=' 请到原助手中确认授权回复查看结果决定是否继续失败原因打开该对话进度'
          '此处仅消除本机的新完成提醒已读状态由记录')
    label(team, 25, 401, 430, 44, 18, ' ', dim, 'center', 'team_detail',
          font_charset=numerals + '上下滑翻页仅显示部分明细点按查看任务详情已接入来源'
          '原生未读新完成待处理授权输入中断失败运行机远端助手不审批请到操作时间状态以为准')
    pager(team, 'team_page', 3)
