"""Duplicate Image Pro — CPU-only image matching and reversible quarantine."""
from __future__ import annotations
import csv
import hashlib
import json
import math
import os
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Callable

import numpy as np
from PIL import Image, ImageOps

EXTENSIONS = {'.jpg','.jpeg','.jfif','.png','.webp','.bmp','.gif','.tif','.tiff','.ico','.avif'}
QUARANTINE = '.duplicate_image_quarantine'
RESAMPLE = Image.Resampling.LANCZOS
N = 32
DCT = np.cos(np.pi / N * (np.arange(N) + .5)[None, :] * np.arange(8)[:, None])
DCT[0] *= 1 / math.sqrt(2)

def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()

def signature(path: Path) -> tuple[int, int, int, int]:
    s = path.stat()
    return s.st_size, s.st_mtime_ns, s.st_dev, s.st_ino

def linked(path: Path) -> bool:
    return path.is_symlink() or getattr(os.path, 'isjunction', lambda p: False)(path)

def bits(values: np.ndarray) -> int:
    return int.from_bytes(np.packbits(values.flatten()).tobytes(), 'big')

@dataclass
class Item:
    path: Path
    root: Path
    size: int
    stamp: tuple
    sha: str
    width: int
    height: int
    fmt: str
    frames: int
    pixel: str = ''
    phash: int = 0
    dhash: int = 0
    thumb: np.ndarray | None = field(default=None, repr=False)
    sharpness: float = 0
    metadata: bool = False
    transparency: bool = False

    @property
    def resolution(self):
        return self.width * self.height

    @property
    def quality(self):
        # Heuristic, not an objective visual-quality measurement.
        lossless = self.fmt in ('PNG','BMP','TIFF')
        return (self.resolution, self.transparency, lossless, round(self.sharpness, 1),
                self.metadata, self.size)

@dataclass
class Group:
    members: list[Item]
    kind: str
    keeper: Item
    differences: dict[str, str] = field(default_factory=dict)

@dataclass
class Result:
    groups: list[Group]
    scanned: int
    errors: list[str]
    cancelled: bool = False

def inspect(path: Path, root: Path) -> Item:
    before = signature(path)
    sha = hash_file(path)
    with Image.open(path) as source:
        frames = getattr(source,'n_frames',1)
        fmt = source.format or '?'
        metadata = bool(source.info.get('exif') or source.info.get('icc_profile'))
        # Decode every animation/page before trusting exact file duplicates.
        if frames > 1:
            for frame in range(frames):
                source.seek(frame)
                source.load()
            source.seek(0)
        image = ImageOps.exif_transpose(source)
        image.load()
        w,h = image.size
        item = Item(path, root, before[0], before, sha, w,h,fmt,frames, metadata=metadata)
        # Avoid treating a first frame, 16-bit or CMYK conversion as full content.
        if frames == 1 and image.mode in ('RGB','RGBA','L','LA','P','1'):
            rgba = image.convert('RGBA')
            alpha = rgba.getchannel('A')
            item.transparency = alpha.getextrema()[0] < 255
            # ICC differences can affect display; include profile for exact pixel match.
            p = hashlib.sha256()
            p.update(f'{w}x{h}:'.encode())
            p.update(source.info.get('icc_profile') or b'')
            # hash in strips, avoiding a second whole-image buffer
            for y in range(0,h,128):
                p.update(rgba.crop((0,y,w,min(y+128,h))).tobytes())
            item.pixel = p.hexdigest()
            rgb = Image.new('RGB', rgba.size, 'white')
            rgb.paste(rgba, mask=alpha)
            gray = np.asarray(rgb.convert('L').resize((32,32),RESAMPLE),dtype=np.float32)
            coeff = DCT @ gray @ DCT.T
            med = np.median(coeff.flatten()[1:])
            masks = coeff > med
            masks[0,0] = False
            item.phash = bits(masks)
            dg = np.asarray(rgb.convert('L').resize((9,8),RESAMPLE))
            item.dhash = bits(dg[:,1:] > dg[:,:-1])
            # Small RGB thumbnail avoids grayscale-only collisions.
            item.thumb = np.asarray(rgb.resize((48,48),RESAMPLE)).copy()
            blur = np.asarray(rgb.convert('L').resize((128,128),RESAMPLE),dtype=np.float32)
            lap = 4*blur[1:-1,1:-1]-blur[:-2,1:-1]-blur[2:,1:-1]-blur[1:-1,:-2]-blur[1:-1,2:]
            item.sharpness = float(np.var(lap))
            # Transparent or ICC-tagged pictures require exact matching in v1.
            if item.transparency or source.info.get('icc_profile'):
                item.thumb = None
    if signature(path) != before:
        raise ValueError('檔案在掃描期間被修改')
    return item

def distance(a:int,b:int)->int:
    return (a^b).bit_count()

def similar(a: Item,b: Item, level: str='strict') -> tuple[bool,str]:
    if a.sha == b.sha: return True, 'SHA-256 相同'
    if a.pixel and a.pixel == b.pixel: return True, '像素一致'
    if a.thumb is None or b.thumb is None:
        return False,'不支援感知比較'
    lim = (6,10,9.0,0.025) if level=='strict' else (10,16,15.0,0.05)
    aspect = abs(math.log((a.width/a.height)/(b.width/b.height)))
    ph,dh=distance(a.phash,b.phash),distance(a.dhash,b.dhash)
    if aspect > lim[3] or ph>lim[0] or dh>lim[1]:
        return False,'特徵差異過大'
    delta=np.abs(a.thumb.astype(np.int16)-b.thumb.astype(np.int16))
    mae=float(delta.mean())
    # A locally edited image can have low overall MAE. Reject large local differences.
    blocks=delta.reshape(6,8,6,8,3).mean(axis=(1,3,4))
    ok=mae<=lim[2] and float(blocks.max())<=lim[2]*3
    return ok, f'pHash {ph}/64、dHash {dh}/64、平均色差 {mae:.1f}/255'

class BKTree:
    """Hamming metric index: avoids full Cartesian search in typical collections."""
    def __init__(self): self.root=None
    def add(self, value:int, index:int):
        if self.root is None:
            self.root=(value,[index],{}); return
        node=self.root
        while True:
            d=distance(value,node[0])
            if d==0:
                node[1].append(index); return
            if d not in node[2]:
                node[2][d]=(value,[index],{}); return
            node=node[2][d]
    def query(self,value:int,radius:int):
        stack=[self.root] if self.root else []
        while stack:
            key,indices,children=stack.pop()
            d=distance(key,value)
            if d<=radius: yield from indices
            stack.extend(child for edge,child in children.items() if d-radius<=edge<=d+radius)

def scan(roots, recursive=True, level='strict', progress:Callable=lambda *x:None, cancel:Event|None=None)->Result:
    cancel=cancel or Event()
    errors=[]; items=[]; paths=[]; seen=set()
    def err(e): errors.append(str(e))
    rootpaths=sorted({Path(r).resolve(strict=True) for r in roots},key=lambda p:(len(p.parts),str(p)))
    for root in rootpaths:
        if not root.is_dir(): raise ValueError(f'不是目錄：{root}')
        for directory,dirs,files in os.walk(root, followlinks=False,onerror=err):
            if cancel.is_set(): return Result([],0,errors,True)
            base=Path(directory)
            dirs[:]=[d for d in dirs if d!=QUARANTINE and not linked(base/d)] if recursive else []
            for name in files:
                path=base/name
                if path.suffix.lower() not in EXTENSIONS or linked(path): continue
                key=os.path.normcase(str(path))
                if key in seen: continue
                seen.add(key); paths.append((path,root))
            progress('列舉圖片',len(paths),0,str(base))
    for i,(p,r) in enumerate(paths,1):
        if cancel.is_set(): return Result([],len(items),errors,True)
        try: items.append(inspect(p,r))
        except Exception as e: errors.append(f'{p}: {e}')
        progress('分析圖片',i,len(paths),str(p))
    # Exact byte and decoded pixel equivalence buckets, then near-image grouping.
    exact=defaultdict(list); px=defaultdict(list)
    for item in items:
        exact[item.sha].append(item)
    for same in exact.values():
        top=same[0]; px[('pixel',top.pixel) if top.pixel else ('sha',top.sha)].extend(same)
    clusters=[sorted(bucket,key=lambda x:(x.quality,str(x.path)),reverse=True) for bucket in px.values()]
    clusters.sort(key=lambda x:(x[0].quality,str(x[0].path)),reverse=True)
    tree=BKTree(); groups=[]; used=set()
    if level!='exact':
        for i,cl in enumerate(clusters):
            if cl[0].thumb is not None: tree.add(cl[0].phash,i)
    for i,cl in enumerate(clusters):
        if cancel.is_set(): return Result([],len(items),errors,True)
        if i in used: continue
        top=cl[0]; members=list(cl); used.add(i)
        diff={str(x.path):similar(top,x,level)[1] for x in cl[1:]}
        if level!='exact' and top.thumb is not None:
            for j in tree.query(top.phash,6 if level=='strict' else 10):
                if cancel.is_set(): return Result([],len(items),errors,True)
                if j in used: continue
                other=clusters[j]
                # Complete-link across representatives, preventing chain mergers.
                ok,why=similar(top,other[0],level)
                if ok and all(similar(x,other[0],level)[0] for x in members if x.sha!=top.sha and x.pixel!=top.pixel):
                    used.add(j); members.extend(other)
                    for x in other: diff[str(x.path)]=similar(top,x,level)[1]
        if len(members)>1:
            kind='檔案完全一致' if len({x.sha for x in members})==1 else (
                '像素完全一致' if top.pixel and all(x.pixel==top.pixel for x in members) else '高度相似（需人工確認）')
            groups.append(Group(members,kind,top,diff))
        progress('建立比對群組',i+1,len(clusters),str(top.path))
    return Result(groups,len(items),errors)

def export_csv(path:Path,groups:list[Group],selected:set[str]):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f); w.writerow(['群組','辨識類型','建議保留','已選隔離','路徑','解析度','格式','Bytes','清晰度參考','SHA256','差異'])
        for i,g in enumerate(groups,1):
            for x in g.members:
                # Protect spreadsheet consumers against formula injection.
                safe=lambda s: "'"+s if s.startswith(('=','+','-','@','\t','\r')) else s
                w.writerow([i,g.kind,x is g.keeper,str(x.path) in selected,safe(str(x.path)),f'{x.width}x{x.height}',x.fmt,x.size,round(x.sharpness,2),x.sha,g.differences.get(str(x.path),'保留基準')])

def _append(path:Path,record:dict):
    with path.open('a',encoding='utf-8') as f:
        f.write(json.dumps(record,ensure_ascii=False)+'\n'); f.flush(); os.fsync(f.fileno())

def _valid(item:Item):
    if linked(item.path) or signature(item.path)!=item.stamp or hash_file(item.path)!=item.sha or signature(item.path)!=item.stamp:
        raise ValueError(f'掃描後檔案已變更：{item.path}')

def quarantine(groups:list[Group], selected:set[str], progress=lambda *x:None):
    """Quarantine on same filesystem using atomic rename. One manifest per scan root."""
    moved=[]; errors=[]; manifests=set()
    run=time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:12]
    for g in groups:
        pending=[x for x in g.members if str(x.path) in selected]
        if not pending: continue
        if any(x is g.keeper for x in pending):
            errors.append(f'保留檔被選取，跳過群組：{g.keeper.path}'); continue
        for x in pending:
            try:
                _valid(g.keeper); _valid(x)
                if x.path.resolve()!=x.path or g.keeper.path.resolve()!=g.keeper.path:
                    raise ValueError('路徑已變成連結')
                base=x.root/QUARANTINE
                if linked(base): raise ValueError('隔離目錄是連結')
                folder=base/run
                folder.mkdir(parents=True,exist_ok=True)
                destdir=folder/uuid.uuid4().hex
                destdir.mkdir()
                dest=destdir/x.path.name
                log=folder/'manifest.jsonl'
                if folder.stat().st_dev!=x.path.stat().st_dev:
                    raise ValueError('來源與隔離區不同磁碟，已跳過')
                record={'source':str(x.path),'destination':str(dest),'sha256':x.sha,'keeper':str(g.keeper.path)}
                _append(log,dict(record,status='planned'))
                manifests.add(log)
                if dest.exists(): raise FileExistsError(dest)
                os.rename(x.path,dest)
                moved.append(str(x.path))
                _append(log,dict(record,status='moved'))
            except Exception as e: errors.append(f'{x.path}: {e}')
            progress('隔離檔案',len(moved),len(selected),str(x.path))
    return moved,errors,sorted(manifests)

def restore(manifest:Path):
    """Restore planned or completed moves; no overwrite, no cross-volume copy."""
    restored=[]; errors=[]
    manifest=manifest.resolve(strict=True)
    folder=manifest.parent
    if folder.parent.name != QUARANTINE or manifest.name!='manifest.jsonl':
        raise ValueError('請選擇隔離區內的 manifest.jsonl')
    root=folder.parent.parent
    records={}
    for line in manifest.read_text(encoding='utf-8').splitlines():
        try:
            record=json.loads(line)
            records[record['destination']]=record
        except (ValueError,KeyError): errors.append('略過不完整的紀錄列')
    for record in records.values():
        if record.get('status')=='restored': continue
        try:
            dest=Path(record['destination']); source=Path(record['source'])
            if not dest.resolve().is_relative_to(folder) or not source.resolve().is_relative_to(root) or source.resolve().is_relative_to(folder.parent):
                raise ValueError('紀錄路徑不合法')
            if not dest.exists(): continue
            if linked(dest) or source.exists() or source.is_symlink():
                raise ValueError('原路徑已存在或隔離檔為連結')
            if hash_file(dest)!=record['sha256']: raise ValueError('隔離檔內容已改變')
            source.parent.mkdir(parents=True,exist_ok=True)
            # Hard-link creation is exclusive; ensures existing files are never replaced.
            # If filesystem lacks hard links, report and leave quarantine intact.
            if os.name=='nt':
                # Windows rename is exclusive (fails if target exists).
                os.rename(dest,source)
            else:
                os.link(dest,source)
                dest.unlink()
            restored.append(str(source))
            _append(manifest,dict(record,status='restored'))
        except Exception as e: errors.append(f"{record.get('source')}: {e}")
    return restored,errors
