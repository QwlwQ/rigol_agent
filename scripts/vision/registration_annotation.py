"""Side-by-side point editor. Matplotlib toolbar provides zoom and pan."""
from copy import deepcopy
import tkinter as tk
from tkinter import messagebox, ttk

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure


def annotate(images, document, save):
    window = tk.Tk()
    window.title("工业相机 → D435i RGB · 对应点标注")
    figure = Figure(figsize=(12, 4.5), dpi=100)
    axes = figure.subplots(1, 2)
    figure.subplots_adjust(left=.035, right=.99, bottom=.08, top=.92, wspace=.09)
    for axis, img, label in zip(axes, images, ("MindVision", "D435i RGB")):
        axis.imshow(img[:, :, ::-1], interpolation="nearest")
        axis.set_title(label)
    canvas = FigureCanvasTkAgg(figure, window)
    canvas.get_tk_widget().pack(fill="both", expand=True)
    toolbar = NavigationToolbar2Tk(canvas, window)
    toolbar.update()
    table = ttk.Treeview(window, columns=("id", "I", "D", "role", "description"), show="headings", height=5)
    for name, width in zip(table["columns"], (70, 150, 150, 110, 380)):
        table.heading(name, text=name)
        table.column(name, width=width)
    table.pack(fill="x")
    controls = ttk.Frame(window)
    controls.pack(fill="x")
    note = tk.StringVar()
    role = tk.StringVar(value="fit")
    ttk.Label(controls, text="备注").pack(side="left")
    ttk.Entry(controls, textvariable=note, width=28).pack(side="left")
    ttk.Combobox(controls, textvariable=role, values=("fit", "validation"),
                 state="readonly", width=11).pack(side="left")
    status = tk.StringVar()
    ttk.Label(window, textvariable=status).pack()
    points = document["points"]
    history = []
    artists = []
    pending = None
    editing = None
    saved = deepcopy(points)

    def refresh():
        for artist in artists:
            artist.remove()
        artists.clear()
        table.delete(*table.get_children())
        for p in points:
            ident = p["point_id"]
            table.insert("", "end", iid=ident, values=(ident, p["industrial"], p["d435"], p["role"], p.get("description","")))
            color = "cyan" if p["role"]=="fit" else "orange"
            for axis, key in zip(axes, ("industrial", "d435")):
                x, y = p[key]
                artists.extend(axis.plot(x,y,"+",color=color,ms=10))
                artists.append(axis.annotate(ident,(x,y),xytext=(4,3),textcoords="offset points",color=color))
        if pending:
            artists.extend(axes[0].plot(*pending,"x",color="red"))
        status.set(f"{len(points)} 对 · {editing or '新点'} · " +
                   ("在右图点击同一特征" if pending else "在左图点击特征") +
                   " · 工具栏放大/平移后，再次点该工具退出导航即可标点")
        canvas.draw_idle()

    def selected():
        return next((p for p in points if p["point_id"] in table.selection()),None)

    def load_fields(event=None):
        p = selected()
        if p:
            role.set(p["role"])
            note.set(p.get("description",""))

    def click(event):
        nonlocal pending, editing
        if toolbar.mode or event.button != 1 or event.inaxes is None:
            return
        x,y=event.xdata,event.ydata
        if x is None or y is None or not (0<=x<images[0].shape[1] and 0<=y<images[0].shape[0]):
            return
        pos=[round(x,2),round(y,2)]
        if event.inaxes is axes[0]:
            pending=pos
        elif pending and event.inaxes is axes[1]:
            history.append(deepcopy(points))
            p=next((p for p in points if p["point_id"]==editing),None)
            if p is None:
                number=max((int(p["point_id"][1:]) for p in points),default=0)+1
                p={"point_id":f"P{number}"}
                points.append(p)
            p.update(industrial=pending,d435=pos,description=note.get(),role=role.get())
            pending=editing=None
            note.set("")
        refresh()

    def change(action):
        nonlocal pending, editing
        p=selected()
        if action=="undo":
            if pending or editing:
                pending=editing=None
            elif history:
                points[:]=history.pop()
        elif p:
            pending=editing=None
            if action=="remark":
                editing=p["point_id"]
                load_fields()
            else:
                history.append(deepcopy(points))
                if action=="delete":
                    points.remove(p)
                else:
                    p.update(description=note.get(),role=role.get())
        refresh()

    def store():
        nonlocal saved
        if pending or editing:
            messagebox.showinfo("未完成","请先完成配对或撤销当前点")
            return False
        try:
            save()
        except (ValueError,OSError) as exc:
            messagebox.showerror("保存失败",str(exc))
            return False
        saved=deepcopy(points)
        status.set(f"已保存 {len(points)} 对")
        return True

    def close():
        if saved!=points or editing or pending:
            reply=messagebox.askyesnocancel("退出","保存更改后退出？")
            if reply is None or (reply and not store()):
                return
        window.destroy()

    for title,action in (("撤销","undo"),("删除选中","delete"),("重标选中","remark"),("更新备注/分组","update")):
        ttk.Button(controls,text=title,command=lambda key=action: change(key)).pack(side="left")
    ttk.Button(controls,text="保存",command=store).pack(side="left")
    table.bind("<<TreeviewSelect>>",load_fields)
    window.bind("<Control-s>",lambda e:store())
    window.bind("<Control-z>",lambda e:change("undo"))
    window.protocol("WM_DELETE_WINDOW",close)
    canvas.mpl_connect("button_press_event",click)
    refresh()
    window.mainloop()
