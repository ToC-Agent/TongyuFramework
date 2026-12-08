"""Optional Windows Qt smoke check. Run with existing desktop Python.
Usage: python check_ui.py D:\\Tongyu\\TongyuFramework
No Brain connection or real model invocation.
"""
import os
import sys
import tempfile
from pathlib import Path

root=Path(sys.argv[1]).resolve()
if not (root/'desktop'/'tongyu_desktop'/'app.py').is_file():
    raise SystemExit('Invalid framework directory')
sys.path.insert(0,str(root/'desktop'))
sys.argv=[sys.argv[0],'--dev']
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
with tempfile.TemporaryDirectory() as temp:
    os.environ['LOCALAPPDATA']=temp
    from PySide6.QtWidgets import QApplication
    from tongyu_desktop.app import Window, STYLE
    app=QApplication(sys.argv);app.setStyleSheet(STYLE)
    w=Window();w.show();app.processEvents()
    assert w.nav.count()==4 and w.work_pages.count()==7
    assert w.capability_tabs.count()==3
    assert [w.capability_tabs.tabText(i) for i in range(3)]==['专家','技能','连接器']
    w.logged_in=True;w.pages.setCurrentWidget(w.chat_page)
    expert={'id':'research','name':'科研专家','prompt':'Research and analysis','scope':'public','enabled':True,'catalog_version':1}
    team={'id':'research-team','name':'科研专家团','members':['research','planner']}
    caps={'experts':[expert],'teams':[team],'skills':[{'id':'outline','name':'结构化方案','description':'生成方案'}],'connectors':[{'id':'library.search','name':'个人资料检索','status':'available','description':'文本检索'}]}
    w.render_features({'agents':[expert],'caps':caps,'notes':[],'schedules':[]});app.processEvents()
    assert w.expert_list.count()==1 and w.team_list.count()==1
    w.choose_team('research-team');assert w.task_team.currentData()=='research-team'
    w.render_features({'agents':[expert],'caps':caps,'notes':[],'schedules':[]});assert w.task_team.currentData()=='research-team'
    w.output.render('# 标题\n\n**加粗**\n\n| A | B |\n|---|---|\n|1|2|')
    assert '加粗' in w.output.toPlainText() and '**加粗**' not in w.output.toPlainText()
    w.close();app.processEvents()
print('Native Qt construction / card data / team choice / Markdown: PASS')
