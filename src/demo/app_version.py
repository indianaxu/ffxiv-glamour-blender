"""User-managed local version; Gitee release tags define remote versions."""
import json
import re
from app_paths import paths,is_release

REPOSITORY='kilislan-wei/ffxiv_offline_glamour'
RELEASES='https://gitee.com/'+REPOSITORY+'/releases/'
API='https://gitee.com/api/v5/repos/'+REPOSITORY+'/releases'
RELEASE_STAGE={'beta':0,None:1,'fix':2}
RELEASE_TAG=r'v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-(beta|fix)\.(0|[1-9][0-9]*))?'


def version_key(value):
    match=re.fullmatch(RELEASE_TAG,value)if isinstance(value,str)else None
    if match is None:raise ValueError('版本必须为 v主版本.次版本.修订号，可附加 -beta.数字 或 -fix.数字')
    major,minor,patch,stage,number=match.groups()
    return int(major),int(minor),int(patch),RELEASE_STAGE[stage],int(number or 0)


def is_beta(value):
    return version_key(value)[3]==RELEASE_STAGE['beta']


def current_version():
    p=paths()
    declared=json.loads((p.program/'docs/client-version.json').read_bytes())['version']
    version_key(declared)
    return declared


def distribution_label():
    return json.loads((paths().program/'docs/client-version.json').read_bytes()).get('edition_label','')

def can_install():
    # A source checkout is never overwritten by the release updater.
    p=paths()
    return p.program!=p.root and is_release(p.program) and json.loads((p.program/'docs/client-version.json').read_bytes()).get('update_policy')!='manual'
