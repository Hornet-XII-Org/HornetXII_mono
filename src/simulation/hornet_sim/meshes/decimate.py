import struct,sys,numpy as np
src,dst,cell=sys.argv[1],sys.argv[2],float(sys.argv[3])
def load(p):
    f=open(p,'rb');f.read(80);n=struct.unpack('<I',f.read(4))[0]
    return np.frombuffer(f.read(n*50),dtype=np.dtype([('n','<f4',3),('v','<f4',(3,3)),('a','<u2')]))['v'].astype(np.float64)
def vol(t): return np.einsum('ij,ij->i',t[:,0],np.cross(t[:,1],t[:,2])).sum()/6
t=load(src); v=t.reshape(-1,3)
key=np.floor(v/cell).astype(np.int64)
u,inv=np.unique(key,axis=0,return_inverse=True); inv=inv.ravel()
rep=np.zeros((len(u),3)); np.add.at(rep,inv,v); rep/=np.bincount(inv)[:,None]
f=inv.reshape(-1,3)
f=f[(f[:,0]!=f[:,1])&(f[:,1]!=f[:,2])&(f[:,0]!=f[:,2])]
f=np.unique(np.sort(f,1),axis=0,return_index=True)[1]; f=inv.reshape(-1,3)[np.sort(f)] if False else None
fi=inv.reshape(-1,3); ok=(fi[:,0]!=fi[:,1])&(fi[:,1]!=fi[:,2])&(fi[:,0]!=fi[:,2]); fi=fi[ok]
_,idx=np.unique(np.sort(fi,1),axis=0,return_index=True); fi=fi[np.sort(idx)]
nt=rep[fi]
nrm=np.cross(nt[:,1]-nt[:,0],nt[:,2]-nt[:,0]); nrm/=np.linalg.norm(nrm,axis=1,keepdims=True)+1e-12
out=np.zeros(len(nt),dtype=np.dtype([('n','<f4',3),('v','<f4',(3,3)),('a','<u2')]))
out['n']=nrm; out['v']=nt
with open(dst,'wb') as g: g.write(b'decimated base_link'.ljust(80,b' ')); g.write(struct.pack('<I',len(nt))); g.write(out.tobytes())
print(f"cell {cell*1000:.1f}mm: {len(t)} -> {len(nt)} tris, bbox {v.min(0).round(4)}..{v.max(0).round(4)} -> {nt.reshape(-1,3).min(0).round(4)}..{nt.reshape(-1,3).max(0).round(4)}, signed vol {vol(t)*1e3:.3f}L -> {vol(nt)*1e3:.3f}L")
