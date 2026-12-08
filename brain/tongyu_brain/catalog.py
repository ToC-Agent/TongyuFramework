"""D: one centrally published catalog; no user write access to public definitions."""
import argparse
import json
import os
import tempfile
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .db import DEFAULT_AGENTS

BUILTIN_IDS = frozenset(a[0] for a in DEFAULT_AGENTS)


def reserved(aid):
    return aid in BUILTIN_IDS or aid.startswith('public-')


class PublicAgent(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,64}$')
    name: str = Field(min_length=1,max_length=100)
    prompt: str = Field(min_length=1,max_length=8000)
    enabled: bool = True


class PublicTeam(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,64}$')
    name: str = Field(min_length=1,max_length=100)
    members: list[str] = Field(min_length=2,max_length=6)


class Definition(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: int = Field(ge=1)
    agents: list[PublicAgent] = Field(min_length=1,max_length=100)
    teams: list[PublicTeam] = Field(max_length=50)

    @model_validator(mode='after')
    def valid(self):
        ids = {a.id for a in self.agents}
        enabled = {a.id for a in self.agents if a.enabled}
        if len(ids)!=len(self.agents) or not BUILTIN_IDS.issubset(ids) or not all(reserved(i) for i in ids):
            raise ValueError('Retain built-in IDs; new public IDs must start with public-; no duplicates')
        if not enabled:
            raise ValueError('At least one public expert must be enabled')
        if len({t.id for t in self.teams})!=len(self.teams):
            raise ValueError('Duplicate team ID')
        for t in self.teams:
            if len(set(t.members))!=len(t.members) or not set(t.members)<=enabled:
                raise ValueError('Team members must be distinct enabled public experts')
        return self


def defaults():
    names={'general':'通用专家','planner':'规划专家','research':'科研专家','coder':'编程专家','office':'办公专家','reviewer':'审核专家'}
    return Definition(version=1, agents=[PublicAgent(id=i,name=names[i],prompt=p) for i,n,p in DEFAULT_AGENTS], teams=[
        PublicTeam(id='research-team',name='科研专家团',members=['planner','research','reviewer']),
        PublicTeam(id='coding-team',name='编程专家团',members=['planner','coder','reviewer']),
        PublicTeam(id='office-team',name='办公专家团',members=['planner','office','reviewer'])])


class SharedCatalog:
    def __init__(self, root=None):
        self.path = Path(root)/'public_catalog.json' if root is not None else None

    def read(self):
        # Atomic replace gives each request a complete version. No per-user copies.
        if self.path is not None and self.path.is_file():
            return Definition.model_validate_json(self.path.read_text(encoding='utf-8'))
        return defaults()

    def agents(self, enabled_only=False):
        d=self.read()
        return [{**a.model_dump(),'scope':'public','catalog_version':d.version} for a in d.agents if not enabled_only or a.enabled]

    def teams(self):
        d=self.read()
        return [{**t.model_dump(),'catalog_version':d.version} for t in d.teams]

    def publish(self, value):
        if self.path is None: raise ValueError('No writable catalog path')
        d=Definition.model_validate(value)
        if d.version<=self.read().version: raise ValueError('Increase catalog version')
        self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        temp=None
        try:
            with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=self.path.parent,delete=False) as f:
                temp=Path(f.name); f.write(d.model_dump_json(indent=2)); f.flush(); os.fsync(f.fileno())
            temp.chmod(0o600); os.replace(temp,self.path)
        finally:
            if temp: temp.unlink(missing_ok=True)
        return d.version


def main():
    from .config import ACCOUNTS_DIR
    p=argparse.ArgumentParser(description='Administrator-only public expert publishing (run on Brain host)')
    p.add_argument('action',choices=['show','publish']); p.add_argument('file',nargs='?',type=Path)
    p.add_argument('--accounts-dir',type=Path,default=ACCOUNTS_DIR)
    a=p.parse_args(); catalog=SharedCatalog(a.accounts_dir)
    if a.action=='show': print(catalog.read().model_dump_json(indent=2))
    else:
        if not a.file: p.error('publish requires a JSON file')
        print('Published catalog version:',catalog.publish(json.loads(a.file.read_text(encoding='utf-8'))))

if __name__=='__main__': main()
