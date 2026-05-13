import shutil, os, sys
src = r'D:\AI\claude-sandbox\apex'
dst = r'D:\Projects\apex'
if os.path.exists(dst):
    shutil.rmtree(dst)
shutil.copytree(src, dst, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'quota_state.json'))
sys.stderr.write('copied\n')
sys.stderr.write(str(os.listdir(dst)) + '\n')
