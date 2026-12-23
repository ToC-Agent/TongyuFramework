"""Pure geometry helper: use logical pixels and the usable screen rectangle."""


def fit_window(available, decoration=(16, 40), desired=(1440, 900)):
    left,top,width,height=map(int,available)
    frame_w,frame_h=(max(0,int(n)) for n in decoration)
    # Account for the native frame/title bar plus a modest safety margin for
    # high-DPI multi-monitor systems; negative monitor origins are valid.
    frame_w=max(frame_w,16);frame_h=max(frame_h,40)
    margin=12
    w=max(1,min(int(desired[0]),width-frame_w-2*margin))
    h=max(1,min(int(desired[1]),height-frame_h-2*margin))
    x=left+max(0,(width-w-frame_w)//2)
    y=top+max(0,(height-h-frame_h)//2)
    return x,y,w,h
