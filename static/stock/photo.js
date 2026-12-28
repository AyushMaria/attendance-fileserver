// Shrunk in the browser before sending, which also drops where a photo was taken.
async function shrink(f){
  const url=URL.createObjectURL(f), img=new Image();
  try{
    img.src=url;await img.decode();
    const k=Math.min(1,1000/Math.max(img.naturalWidth,img.naturalHeight)), c=document.createElement('canvas');
    c.width=Math.round(img.naturalWidth*k);c.height=Math.round(img.naturalHeight*k);
    const x=c.getContext('2d');x.fillStyle='#fff';x.fillRect(0,0,c.width,c.height);x.drawImage(img,0,0,c.width,c.height);
    return await new Promise((ok,no)=>c.toBlob(b=>b?ok(b):no(new Error()),'image/jpeg',.82));
  }finally{URL.revokeObjectURL(url);}
}
// The model a file is for, from its name: 1805NM01_1.jpg, "NU1805NM01 (2).png", titan-…-1805nm01.webp.
function modelOf(name,known){
  for(const t of name.replace(/\.[^.]+$/,'').toUpperCase().split(/[^A-Z0-9]+/)){
    const c=t.length>=8&&/^N[A-Z]/.test(t)?t.slice(2):t;
    for(const k of [t,c,/\d[WKFACP]$/.test(c)?c.slice(0,-1):c])if(known.has(k))return k;
  }
  return null;
}
// Titan numbers a watch's pictures _1, _2…: the first is the front.
function pictureNo(name){const m=name.match(/[_ (-](\d{1,2})\)?\.[^.]+$/);return m?Number(m[1]):0;}
