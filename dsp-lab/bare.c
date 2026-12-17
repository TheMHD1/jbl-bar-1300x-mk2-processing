#include "blocks.h"
int main(void){
 Blocks b={0};
 setbuf(stdout,NULL);
 int r=open_blocks(&b,6,1,1);fprintf(stderr,"init result %d\n",r);
 if(b.core)fprintf(stderr,"self %d numplanes %u tag %x\n",b.core[0]==(uintptr_t)b.core,b.core[7],b.core[0x8e7c/4]);
 if(b.voc)fprintf(stderr,"sensech %u N %u vocch %u center %u\n",b.sense[1],b.voc[0],b.voc[9],b.voc[10]);
 if(r)return r;fprintf(stderr,"frames %d\n",b.core[0x806c/4]);
 for(int i=0;i<430;i++){
  for(int k=0;k<16;k++){
   for(int t=0;t<N;t++)b.bus[k][t]=k==2?.02f*sinf(.2f*((i*N)+t)):0;
  }
  b.sense_fn(b.sense,b.bus,N);
  float gain=b.bus[32][0];
  for(int k=0;k<16;k++)memcpy(b.bus[k],b.bus[k+16],N*sizeof(float));
  for(int k=0;k<16;k++)for(int t=0;t<N;t++)b.bus[k][t]*=0.002985f;
  b.voc_fn(b.voc,b.bus,N);
  if(!(i%60))printf("block %d gain %.5f out %.8f\n",i,gain,b.bus[18][0]/.002985f);
 }
 close_blocks(&b);
 return 0;
}
