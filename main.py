from __future__ import annotations
import os
import sys
import subprocess
import threading
import queue
import time
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from PIL import Image, ImageOps, ImageTk
from engine import scan, quarantine, restore, export_csv, QUARANTINE

VERSION='1.0.0'

def mb(n): return f'{n/1024**2:,.2f} MB'

class App:
    def __init__(self, root):
        self.root=root; root.title(f'Duplicate Image Pro {VERSION} | 重複圖片管理工具')
        root.geometry('1380x850'); root.minsize(1000,680)
        style=ttk.Style(root)
        if 'vista' in style.theme_names(): style.theme_use('vista')
        style.configure('Treeview',rowheight=27,font=('Microsoft JhengHei UI',10))
        style.configure('TLabel',font=('Microsoft JhengHei UI',10))
        style.configure('TButton',font=('Microsoft JhengHei UI',10),padding=5)
        self.roots=[]; self.groups=[]; self.selected=set(); self.removed=set()
        self.current=None; self.events=queue.Queue(); self.busy=False
        self.cancel=threading.Event(); self.errors=[]; self.images=[]
        self.mode=tk.StringVar(value='嚴格相似'); self.recursive=tk.BooleanVar(value=True)
        self.status=tk.StringVar(value='加入圖片資料夾開始掃描')
        self.summary=tk.StringVar(value='尚未掃描')
        self.controls=[]
        outer=ttk.Frame(root,padding=12); outer.pack(fill='both',expand=True)
        ttk.Label(outer,text='Duplicate Image Pro',font=('Microsoft JhengHei UI',21,'bold')).pack(anchor='w')
        ttk.Label(outer,text='圖片內容辨識 · 品質建議 · 安全隔離與還原').pack(anchor='w',pady=(0,8))
        paths=ttk.LabelFrame(outer,text='掃描來源（可加入多個資料夾）',padding=7); paths.pack(fill='x')
        self.pathbox=tk.Listbox(paths,height=3,selectmode='extended',font=('Microsoft JhengHei UI',10))
        self.pathbox.pack(side='left',fill='both',expand=True)
        pb=ttk.Frame(paths); pb.pack(side='left',padx=6)
        self.button(pb,'新增資料夾',self.add_root).pack(fill='x')
        self.button(pb,'移除來源',self.remove_root).pack(fill='x')
        opts=ttk.Frame(outer); opts.pack(fill='x',pady=8)
        ttk.Label(opts,text='比對模式：').pack(side='left')
        self.combo=ttk.Combobox(opts,state='readonly',textvariable=self.mode,values=['完全一致（檔案／像素）','嚴格相似','寬鬆相似'],width=24)
        self.combo.pack(side='left'); self.controls.append(self.combo)
        rec=ttk.Checkbutton(opts,text='包含子資料夾',variable=self.recursive); rec.pack(side='left',padx=10); self.controls.append(rec)
        self.button(opts,'開始掃描',self.start).pack(side='left',padx=3)
        self.stop=ttk.Button(opts,text='取消掃描',command=self.cancel.set,state='disabled'); self.stop.pack(side='left')
        self.button(opts,'匯出 CSV',self.export).pack(side='right')
        ttk.Label(outer,textvariable=self.summary,font=('Microsoft JhengHei UI',11,'bold')).pack(anchor='w',pady=3)
        paned=ttk.Panedwindow(outer,orient='horizontal'); paned.pack(fill='both',expand=True)
        left=ttk.Frame(paned); right=ttk.Frame(paned); paned.add(left,weight=1); paned.add(right,weight=3)
        ttk.Label(left,text='重複群組').pack(anchor='w')
        self.group_tree=self.tree(left,('type','count','size'),('類型','張數','可隔離大小'),(190,55,100))
        self.group_tree.bind('<<TreeviewSelect>>',self.show_group)
        self.detail=tk.StringVar(value='選取左側群組，檢查建議保留檔與其他圖片')
        ttk.Label(right,textvariable=self.detail,wraplength=800).pack(anchor='w')
        table=ttk.Frame(right); table.pack(fill='both',expand=True)
        self.file_tree=self.tree(table,('action','name','resolution','format','size','path'),('狀態','檔名','解析度','格式','大小','完整路徑'),(95,180,100,60,90,300))
        self.file_tree.bind('<<TreeviewSelect>>',self.preview)
        self.file_tree.bind('<Double-1>',lambda e:self.toggle())
        self.file_tree.tag_configure('keep',foreground='#087548')
        self.file_tree.tag_configure('marked',foreground='#b45309')
        self.file_tree.tag_configure('moved',foreground='#777777')
        row=ttk.Frame(right); row.pack(fill='x',pady=5)
        self.button(row,'勾選／取消選取',self.toggle).pack(side='left')
        self.button(row,'指定為保留檔',self.set_keeper).pack(side='left',padx=4)
        self.button(row,'勾選本組其餘圖片',self.mark_group).pack(side='left')
        self.button(row,'開啟原圖',self.open_image).pack(side='right')
        previews=ttk.Frame(right); previews.pack(fill='x')
        self.preview_a=ttk.LabelFrame(previews,text='建議／指定保留'); self.preview_b=ttk.LabelFrame(previews,text='目前選取')
        for box in (self.preview_a,self.preview_b): box.pack(side='left',fill='both',expand=True,padx=3)
        self.img_labels=[]; self.info_labels=[]
        for box in (self.preview_a,self.preview_b):
            im=ttk.Label(box,anchor='center'); im.pack(fill='both',expand=True)
            inf=ttk.Label(box,wraplength=400,justify='left'); inf.pack(fill='x',padx=6,pady=2)
            self.img_labels.append(im); self.info_labels.append(inf)
        action=ttk.Frame(outer); action.pack(fill='x',pady=7)
        self.button(action,'勾選所有完全一致群組的多餘檔',self.mark_exact).pack(side='left')
        self.button(action,'清除全部勾選',self.clear_marks).pack(side='left',padx=4)
        self.button(action,'隔離已勾選檔案',self.move).pack(side='left',padx=4)
        self.button(action,'依紀錄還原',self.recover).pack(side='left')
        self.button(action,'查看錯誤',self.show_errors).pack(side='right')
        self.bar=ttk.Progressbar(outer,mode='determinate'); self.bar.pack(fill='x')
        ttk.Label(outer,textvariable=self.status,wraplength=1300).pack(anchor='w')
        root.protocol('WM_DELETE_WINDOW',self.close)
        root.after(80,self.poll)
    def tree(self,parent,cols,heads,widths):
        container=ttk.Frame(parent); container.pack(fill='both',expand=True)
        tree=ttk.Treeview(container,columns=cols,show='headings',selectmode='browse',height=8)
        ys=ttk.Scrollbar(container,orient='vertical',command=tree.yview); xs=ttk.Scrollbar(container,orient='horizontal',command=tree.xview)
        tree.configure(yscrollcommand=ys.set,xscrollcommand=xs.set)
        tree.grid(row=0,column=0,sticky='nsew'); ys.grid(row=0,column=1,sticky='ns'); xs.grid(row=1,column=0,sticky='ew')
        container.rowconfigure(0,weight=1); container.columnconfigure(0,weight=1)
        for c,h,w in zip(cols,heads,widths): tree.heading(c,text=h); tree.column(c,width=w,minwidth=45,stretch=False)
        return tree
    def button(self,p,t,fn):
        b=ttk.Button(p,text=t,command=fn); self.controls.append(b); return b
    def add_root(self):
        p=filedialog.askdirectory(title='選擇圖片資料夾')
        if p and p not in self.roots: self.roots.append(p); self.pathbox.insert('end',p)
    def remove_root(self):
        for i in reversed(self.pathbox.curselection()): self.pathbox.delete(i); self.roots.pop(i)
    def set_busy(self,value,scan_job=False):
        self.busy=value
        for b in self.controls:
            b.configure(state=('disabled' if value else ('readonly' if b is self.combo else 'normal')))
        self.stop.configure(state='normal' if value and scan_job else 'disabled')
    def run(self,kind,fn):
        self.set_busy(True,kind=='scan')
        self.bar.configure(value=0); self.last_emit=0
        def worker():
            try: self.events.put(('done',kind,fn()))
            except Exception as e: self.events.put(('error',kind,str(e)))
        threading.Thread(target=worker,daemon=True).start()
    def progress(self,stage,done,total,path):
        now=time.monotonic()
        if now-self.last_emit>.1 or (total and done==total):
            self.last_emit=now; self.events.put(('progress',stage,done,total,path))
    def start(self):
        if not self.roots: return messagebox.showwarning('提示','請先加入資料夾')
        if self.selected and not messagebox.askyesno('重新掃描','重新掃描會清除尚未執行的勾選，繼續？'): return
        roots=list(self.roots); rec=self.recursive.get()
        level={'完全一致（檔案／像素）':'exact','嚴格相似':'strict','寬鬆相似':'relaxed'}[self.mode.get()]
        self.cancel.clear()
        self.run('scan',lambda:scan(roots,rec,level,self.progress,self.cancel))
    def poll(self):
        try:
            for _ in range(200):
                e=self.events.get_nowait()
                if e[0]=='progress':
                    _,stage,done,total,path=e; self.bar.configure(value=100*done/max(total,1) if total else 0)
                    self.status.set(f'{stage}：{done}/{total or "?"} | {path}')
                elif e[0]=='error':
                    self.set_busy(False); self.status.set('作業失敗'); messagebox.showerror('錯誤',e[2])
                else:
                    _,kind,value=e; self.set_busy(False); self.bar.configure(value=100)
                    if kind=='scan':
                        if value.cancelled: self.status.set('掃描已取消，保留上次結果'); continue
                        self.groups=value.groups; self.selected.clear(); self.removed.clear(); self.errors=value.errors; self.scanned=value.scanned
                        self.current=None; self.refresh_groups()
                        self.status.set(f'掃描完成：{value.scanned:,} 張，{len(value.errors)} 筆錯誤／略過')
                    elif kind=='move':
                        moved,errors,logs=value; self.removed.update(moved); self.selected.difference_update(moved); self.errors.extend(errors)
                        self.refresh_groups(); self.status.set(f'已隔離 {len(moved)} 張；失敗 {len(errors)} 張')
                        messagebox.showinfo('隔離結果',f'成功 {len(moved)} 張，失敗 {len(errors)} 張。\n還原紀錄：\n'+'\n'.join(map(str,logs)))
                    elif kind=='restore':
                        restored,errors=value; self.errors.extend(errors)
                        self.groups=[]; self.selected.clear(); self.removed.clear(); self.current=None; self.scanned=0; self.refresh_groups()
                        self.status.set(f'已還原 {len(restored)} 張；失敗 {len(errors)} 張。請重新掃描。')
                        messagebox.showinfo('還原結果',self.status.get())
        except queue.Empty: pass
        self.root.after(80,self.poll)
    def refresh_groups(self):
        old=self.current
        self.group_tree.delete(*self.group_tree.get_children())
        for i,g in enumerate(self.groups):
            active=[x for x in g.members if str(x.path) not in self.removed]
            if len(active)<2: continue
            self.group_tree.insert('','end',iid=str(i),values=(g.kind,len(active),mb(sum(x.size for x in active if x is not g.keeper))))
        children=self.group_tree.get_children()
        if children:
            key=str(old) if str(old) in children else children[0]
            self.group_tree.selection_set(key); self.show_group()
        else:
            self.current=None; self.file_tree.delete(*self.file_tree.get_children()); self.detail.set('沒有待處理的重複群組')
            for im,inf in zip(self.img_labels,self.info_labels): im.configure(image=''); inf.configure(text='')
        self.update_summary()
    def update_summary(self):
        total=sum(x.size for g in self.groups for x in g.members if str(x.path) in self.selected)
        self.summary.set(f'掃描：{getattr(self,"scanned",0):,} 張  |  待處理群組：{len(self.group_tree.get_children()):,}  |  已勾選：{len(self.selected):,} 張 / {mb(total)}  |  已隔離：{len(self.removed)} 張')
    def show_group(self,event=None):
        s=self.group_tree.selection()
        if not s:return
        self.current=int(s[0]); self.refresh_files()
    def refresh_files(self):
        if self.current is None: return
        g=self.groups[self.current]; old=self.file_tree.selection()
        self.file_tree.delete(*self.file_tree.get_children())
        self.detail.set(f'群組 {self.current+1}｜{g.kind}｜推薦保留：{g.keeper.path.name}')
        for i,x in enumerate(g.members):
            path=str(x.path)
            action,tag=('已隔離','moved') if path in self.removed else ('保留','keep') if x is g.keeper else ('✓ 隔離','marked') if path in self.selected else ('待確認','')
            self.file_tree.insert('','end',iid=str(i),values=(action,x.path.name,f'{x.width} × {x.height}',x.fmt,mb(x.size),path),tags=(tag,))
        key=old[0] if old and self.file_tree.exists(old[0]) else next((str(i) for i,x in enumerate(g.members) if x is not g.keeper and str(x.path) not in self.removed),'0')
        self.file_tree.selection_set(key); self.preview(); self.update_summary()
    def active_item(self):
        sel=self.file_tree.selection()
        if self.current is None or not sel:return None
        return self.groups[self.current].members[int(sel[0])]
    def preview(self,event=None):
        if self.current is None:return
        g=self.groups[self.current]; x=self.active_item() or g.keeper
        self.images=[]
        for slot,item in enumerate((g.keeper,x)):
            try:
                with Image.open(item.path) as im:
                    image=ImageOps.exif_transpose(im).convert('RGBA'); image.thumbnail((370,220))
                    photo=ImageTk.PhotoImage(image)
                self.images.append(photo); self.img_labels[slot].configure(image=photo,text='')
            except Exception:
                self.img_labels[slot].configure(image='',text='無法預覽／已隔離')
            self.info_labels[slot].configure(text=f'{item.path.name}\n{item.width} × {item.height} | {item.fmt} | {mb(item.size)}\n'+('保留基準' if item is g.keeper else g.differences.get(str(item.path),'品質由人工判斷')))
    def toggle(self):
        if self.busy:return
        x=self.active_item()
        if not x:return
        if x is self.groups[self.current].keeper or str(x.path) in self.removed:return
        p=str(x.path)
        if p in self.selected:self.selected.remove(p)
        else:self.selected.add(p)
        self.refresh_files()
    def set_keeper(self):
        if self.busy:return
        x=self.active_item()
        if not x or str(x.path) in self.removed:return
        g=self.groups[self.current]
        from engine import similar
        g.keeper=x; self.selected.difference_update(str(y.path) for y in g.members)
        g.differences={str(y.path):similar(x,y,'relaxed')[1] for y in g.members if y is not x}
        self.refresh_files()
    def mark_group(self):
        if self.current is None:return
        g=self.groups[self.current]
        if '相似' in g.kind and not messagebox.askyesno('人工確認','這組為感知相似，可能有細節差異。已確認每張可以隔離？'):return
        self.selected.update(str(x.path) for x in g.members if x is not g.keeper and str(x.path) not in self.removed)
        self.refresh_files()
    def mark_exact(self):
        for g in self.groups:
            if '相似' not in g.kind:
                self.selected.update(str(x.path) for x in g.members if x is not g.keeper and str(x.path) not in self.removed)
        self.refresh_files(); self.update_summary()
    def clear_marks(self):
        self.selected.clear(); self.refresh_files(); self.update_summary()
    def open_image(self):
        x=self.active_item()
        if not x:return
        try:
            if os.name=='nt': os.startfile(str(x.path))
            elif sys.platform=='darwin': subprocess.Popen(['open',str(x.path)])
            else: subprocess.Popen(['xdg-open',str(x.path)])
        except Exception as e: messagebox.showerror('開啟失敗',str(e))
    def export(self):
        if not self.groups:return messagebox.showinfo('提示','沒有掃描結果')
        path=filedialog.asksaveasfilename(defaultextension='.csv',filetypes=[('CSV','*.csv')])
        if path:
            try: export_csv(Path(path),self.groups,self.selected); self.status.set(f'已匯出：{path}')
            except Exception as e: messagebox.showerror('匯出失敗',str(e))
    def move(self):
        if not self.selected:return messagebox.showinfo('提示','尚未勾選任何檔案')
        if not messagebox.askyesno('確認隔離',f'將移動 {len(self.selected)} 張圖片至來源內的 {QUARANTINE}。\n不會永久刪除，且暫時不會釋放磁碟容量。\n保留檔將重新驗證。確定繼續？'):return
        sel=set(self.selected); self.run('move',lambda:quarantine(self.groups,sel,self.progress))
    def recover(self):
        path=filedialog.askopenfilename(title='選擇隔離區 manifest.jsonl',filetypes=[('隔離紀錄','*.jsonl'),('所有檔案','*')])
        if path and messagebox.askyesno('確認還原','恢復至原路徑；既有檔案不會被覆蓋。繼續？'):
            self.run('restore',lambda:restore(Path(path)))
    def show_errors(self):
        w=tk.Toplevel(self.root); w.title(f'錯誤紀錄（{len(self.errors)} 筆）'); w.geometry('900x450')
        t=tk.Text(w,wrap='word'); sc=ttk.Scrollbar(w,command=t.yview); t.configure(yscrollcommand=sc.set)
        sc.pack(side='right',fill='y'); t.pack(fill='both',expand=True)
        t.insert('end','\n'.join(self.errors) or '沒有錯誤'); t.configure(state='disabled')
    def close(self):
        if self.busy: return messagebox.showinfo('作業進行中','請等待作業完成；掃描可取消。')
        self.root.destroy()

def main():
    if os.name=='nt':
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception: pass
    root=tk.Tk(); App(root); root.mainloop()
if __name__=='__main__':main()
