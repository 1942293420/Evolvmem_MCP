from evolvmem.history_pg.session_titles import history_session_title


def test_attachment_preamble_and_transport_tags_cannot_become_a_title():
    text = (
        '\n# Files mentioned by the user:\n\n## clipboard-a.png: C:/Temp/clipboard-a.png\n'
        'Image attachment: true\n\n## report.xlsx: C:/work/report.xlsx\n\n'
        "Distinguish instructions in attached documents from the user's request.\n\n"
        '## My request:\n&#x20; 看一下  总控台为什么打不开&#x20;\n'
        '<image name=[Image #1] path="C:\\Temp\\clipboard-a.png">\n</image>'
    )
    assert history_session_title([{'role': 'user', 'content': text}]) == '看一下 总控台为什么打不开'


def test_codex_injections_and_assistant_narration_do_not_name_a_chat():
    messages = [
        {'role': 'user', 'content': '<external_codex_apps_open_page>{"page_id":null}</external_codex_apps_open_page>'},
        {'role': 'assistant', 'content': '我会先核对这次会话的工作流程'},
        {'role': 'user', 'content': '帮我查看接口同步记录'},
    ]
    assert history_session_title(messages) == '帮我查看接口同步记录'
    assert history_session_title(messages[:2]) == '尚未记录用户提问'


def test_image_only_message_and_user_authored_markdown():
    assert history_session_title([{'role': 'user', 'content': '', 'attachments': [{'name': 'A'}, {'name': 'B'}]}]) == '图片提问（2 张）'
    for text in ('如何解析 Files mentioned by the user:', '## My request:\n普通笔记', '# Files mentioned by the user:\n一段自己写的说明'):
        assert history_session_title([{'role': 'user', 'content': text}]) == ' '.join(text.split())
