import os, sys, shutil
print('中文 ready', flush=True)
print('size', shutil.get_terminal_size((80,24)).columns, shutil.get_terminal_size((80,24)).lines, flush=True)
value = os.read(0, 1)
print('input=' + value.decode('utf-8', 'replace'), flush=True)
