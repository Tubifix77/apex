"""strip_keys.py — blank all api_key values in config.yaml before git push."""
import re, sys

with open('config.yaml', encoding='utf-8') as f:
    c = f.read()

# Replace any set api_key value with empty string
cleaned = re.sub(r"(    api_key: ')[^']*(')", r"\1\2", c)
cleaned = re.sub(r'(    api_key: ")[^"]*(")', r'\1\2', cleaned)

with open('config.yaml', 'w', encoding='utf-8') as f:
    f.write(cleaned)

# Verify
remaining = re.findall(r"api_key: '([^']+)'", cleaned)
remaining += re.findall(r'api_key: "([^"]+)"', cleaned)
if remaining:
    sys.stderr.write(f'WARNING: {len(remaining)} keys still set\n')
else:
    sys.stderr.write('All API keys stripped\n')
