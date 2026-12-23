"""Draws the pictures shown on the 3D model's screens into ../renders/ (needs cairocffi)."""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
os.chdir(os.path.join(HERE, "..", "renders"))
import math, cairocffi as cairo
from make_art import rgb, rrect, lin, tile, gloss, TILES, cloud
def top(w=800,h=480):
    s=cairo.ImageSurface(cairo.FORMAT_ARGB32,w,h); c=cairo.Context(s)
    c.set_source(lin(0,0,0,h,[(0,rgb("#eaf8ff")),(0.6,rgb("#63bfff")),(1,rgb("#1b7fd8"))])); c.rectangle(0,0,w,h); c.fill()
    cloud(c,w*0.08,h*0.2,h*0.08,0.9); cloud(c,w*0.65,h*0.12,h*0.06,0.7)
    # app window (video player)
    wx,wy,ww,wh=w*0.12,h*0.14,w*0.62,h*0.62
    c.set_source_rgba(0,0.15,0.35,0.25); rrect(c,wx+8,wy+12,ww,wh,18); c.fill()
    c.set_source_rgba(1,1,1,0.97); rrect(c,wx,wy,ww,wh,18); c.fill()
    c.set_source(lin(0,wy,0,wy+44,[(0,rgb("#7fd0ff")),(1,rgb("#1f86e0"))])); rrect(c,wx,wy,ww,44,18); c.fill(); c.rectangle(wx,wy+26,ww,18); c.fill()
    vx,vy,vw,vh=wx+18,wy+60,ww-36,wh-78
    c.set_source(lin(0,vy,0,vy+vh,[(0,rgb("#ffcf6b")),(1,rgb("#ff7a59"))])); rrect(c,vx,vy,vw,vh,10); c.fill()
    c.set_source_rgba(1,1,1,0.95); c.move_to(vx+vw*0.44,vy+vh*0.3); c.line_to(vx+vw*0.44,vy+vh*0.7); c.line_to(vx+vw*0.6,vy+vh*0.5); c.close_path(); c.fill()
    # cursor
    x,y,k=wx+ww*0.92,wy+wh*0.95,2.2
    c.move_to(x,y); c.line_to(x,y+22*k); c.line_to(x+6*k,y+16*k); c.line_to(x+10*k,y+25*k); c.line_to(x+13*k,y+23.5*k); c.line_to(x+9*k,y+15*k); c.line_to(x+16*k,y+15*k); c.close_path()
    c.set_source_rgb(1,1,1); c.fill_preserve(); c.set_source_rgb(0.05,0.1,0.2); c.set_line_width(2.5); c.stroke()
    s.write_to_png('top.png')
def bottom(w=640,h=480):
    s=cairo.ImageSurface(cairo.FORMAT_ARGB32,w,h); c=cairo.Context(s)
    c.set_source(lin(0,0,0,h,[(0,rgb("#0d2a4f")),(1,rgb("#061629"))])); c.rectangle(0,0,w,h); c.fill()
    cols=TILES+[("#ec4899","#f9a8d4"),("#06b6d4","#a5f3fc")]
    ts=150; gx=(w-3*ts-2*40)/2; gy=(h-2*ts-40)/2
    for i in range(6):
        tile(c,gx+(i%3)*(ts+40),gy+(i//3)*(ts+40),ts,cols[i],4)
    s.write_to_png('bottom.png')
top(); bottom(); print('ok')

def desk(w=1600,h=900):
    s=cairo.ImageSurface(cairo.FORMAT_ARGB32,w,h); c=cairo.Context(s)
    c.set_source(lin(0,0,0,h,[(0,rgb("#eaf8ff")),(0.55,rgb("#5fbcff")),(1,rgb("#167ad6"))])); c.rectangle(0,0,w,h); c.fill()
    cloud(c,w*0.1,h*0.18,h*0.07,0.9); cloud(c,w*0.6,h*0.1,h*0.05,0.7)
    for i in range(4):  # desktop icons
        x,y=40,60+i*120
        tile(c,x,y,70,TILES[i],3)
    c.set_source_rgba(1,1,1,0.35); c.rectangle(0,h-56,w,56); c.fill()   # taskbar
    c.set_source(lin(0,h-56,0,h,[(0,(1,1,1,0.6)),(1,(1,1,1,0.1))])); c.rectangle(0,h-56,w,28); c.fill()
    s.write_to_png('desk.png')
def win(w=800,h=520):
    s=cairo.ImageSurface(cairo.FORMAT_ARGB32,w,h); c=cairo.Context(s)
    c.set_source_rgba(1,1,1,1); rrect(c,0,0,w,h,26); c.fill()
    c.set_source(lin(0,0,0,64,[(0,rgb("#7fd0ff")),(1,rgb("#1f86e0"))])); rrect(c,0,0,w,64,26); c.fill(); c.rectangle(0,36,w,28); c.fill()
    vx,vy,vw,vh=24,86,w-48,h-110
    c.set_source(lin(0,vy,0,vy+vh,[(0,rgb("#ffcf6b")),(1,rgb("#ff7a59"))])); rrect(c,vx,vy,vw,vh,14); c.fill()
    c.set_source_rgba(1,1,1,0.95); c.move_to(vx+vw*0.44,vy+vh*0.3); c.line_to(vx+vw*0.44,vy+vh*0.7); c.line_to(vx+vw*0.6,vy+vh*0.5); c.close_path(); c.fill()
    s.write_to_png('win.png')
desk(); win(); print('ok2')
