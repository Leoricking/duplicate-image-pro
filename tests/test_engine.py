import tempfile
import unittest
import shutil
from pathlib import Path
from threading import Event
import numpy as np
from PIL import Image, ImageDraw
from engine import scan, quarantine, restore, export_csv, inspect, similar, BKTree, QUARANTINE

def picture():
    im=Image.new('RGB',(640,480),'#cad5e1')
    d=ImageDraw.Draw(im)
    d.rectangle((10,30,260,280),fill='#a12453')
    d.ellipse((320,70,610,400),fill='#2e7b5a')
    d.polygon([(12,460),(230,120),(430,460)],fill='#3451a7')
    d.line((2,2,630,470),fill='black',width=7)
    return im

class EngineTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name); self.a=self.root/'A'; self.b=self.root/'B'
        self.a.mkdir(); self.b.mkdir()
        self.img=picture(); self.src=self.a/'高品質.png'; self.img.save(self.src)
    def tearDown(self): self.temp.cleanup()
    def copies(self):
        copy=self.b/'改名.png'; shutil.copyfile(self.src,copy)
        return copy
    def test_byte_duplicate_and_overlap(self):
        self.copies(); r=scan([self.root,self.a,self.b],level='exact')
        self.assertEqual(r.scanned,2); self.assertEqual(len(r.groups),1)
        self.assertEqual(r.groups[0].kind,'檔案完全一致')
    def test_pixel_different_format(self):
        self.img.save(self.b/'other.bmp')
        r=scan([self.a,self.b],level='exact')
        self.assertEqual(r.groups[0].kind,'像素完全一致')
    def test_resize_and_reencode(self):
        self.img.resize((320,240)).save(self.b/'small.jpg',quality=65)
        r=scan([self.root])
        self.assertEqual(len(r.groups),1)
        self.assertEqual(r.groups[0].keeper.path,self.src)
        self.assertIn('相似',r.groups[0].kind)
    def test_different_content_and_same_name(self):
        Image.new('RGB',(640,480),'yellow').save(self.b/self.src.name)
        self.assertFalse(scan([self.root]).groups)
    def test_same_layout_different_color(self):
        altered=self.img.point(lambda v:255-v)
        altered.save(self.b/'negative.png')
        self.assertFalse(scan([self.root]).groups)
    def test_local_edit(self):
        altered=self.img.copy(); ImageDraw.Draw(altered).rectangle((0,0,110,110),fill='black')
        altered.save(self.b/'edit.png')
        self.assertFalse(scan([self.root]).groups)
    def test_corrupt_and_animation(self):
        (self.b/'bad.jpg').write_bytes(b'bad')
        self.img.save(self.b/'animated.gif',save_all=True,append_images=[Image.new('RGB',self.img.size,'red')],duration=100)
        r=scan([self.root]); self.assertEqual(len(r.errors),1); self.assertFalse(r.groups)
    def test_exif_rotation(self):
        exif=Image.Exif(); exif[274]=6
        rotated=self.img.transpose(Image.Transpose.ROTATE_90)
        rotated.save(self.b/'rotated.jpg',quality=95,exif=exif)
        r=scan([self.root]); self.assertEqual(len(r.groups),1)
    def test_recursive_and_cancel(self):
        self.copies()
        self.assertEqual(scan([self.root],False).scanned,0)
        e=Event();e.set();self.assertTrue(scan([self.root],cancel=e).cancelled)
    def test_quarantine_restore(self):
        self.copies(); r=scan([self.root]);g=r.groups[0]
        x=next(x for x in g.members if x is not g.keeper)
        moved,errors,logs=quarantine(r.groups,{str(x.path)})
        self.assertEqual(moved,[str(x.path)]);self.assertFalse(errors)
        self.assertTrue(g.keeper.path.exists());self.assertFalse(x.path.exists())
        self.assertEqual(scan([self.root]).scanned,1)
        restored,errors=restore(logs[0]);self.assertFalse(errors)
        self.assertEqual(restored,[str(x.path)]);self.assertTrue(x.path.exists())
        self.assertEqual(x.path.read_bytes(),g.keeper.path.read_bytes())
    def test_protect_keeper(self):
        self.copies();r=scan([self.root]);g=r.groups[0]
        moved,errors,_=quarantine(r.groups,{str(x.path) for x in g.members})
        self.assertFalse(moved);self.assertTrue(errors);self.assertTrue(all(x.path.exists() for x in g.members))
    def test_changed_source_or_keeper(self):
        self.copies();r=scan([self.root]);g=r.groups[0];x=next(x for x in g.members if x is not g.keeper)
        g.keeper.path.write_bytes(b'changed')
        moved,errors,_=quarantine(r.groups,{str(x.path)})
        self.assertFalse(moved);self.assertTrue(errors);self.assertTrue(x.path.exists())
    def test_restore_collision(self):
        self.copies();r=scan([self.root]);g=r.groups[0];x=next(x for x in g.members if x is not g.keeper)
        moved,errors,logs=quarantine(r.groups,{str(x.path)});self.assertFalse(errors)
        x.path.write_bytes(b'new')
        restored,errors=restore(logs[0]);self.assertFalse(restored);self.assertTrue(errors)
        self.assertEqual(x.path.read_bytes(),b'new')
    def test_csv(self):
        self.copies();r=scan([self.root]);p=self.root/'out.csv';export_csv(p,r.groups,set())
        self.assertIn('高品質',p.read_text(encoding='utf-8-sig'))
    def test_bktree(self):
        t=BKTree()
        for i,x in enumerate([0,7,8,15,7]):t.add(x,i)
        self.assertEqual(set(t.query(7,1)),{1,3,4})
    def test_many_unique(self):
        rng=np.random.default_rng(42)
        for i in range(80):
            Image.fromarray(rng.integers(0,256,(80,100,3),dtype=np.uint8)).save(self.a/f'{i}.png')
        r=scan([self.root]);self.assertEqual(r.scanned,81);self.assertFalse(r.groups)

if __name__=='__main__':unittest.main()
