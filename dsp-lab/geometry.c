#include "flex.h"
int main(void){
 for(int g=0;g<5;g++){
    struct flex_group f=g ? surround_group : stereo_group;
    if(g>1){
      f.devices[0].azimuth_degrees=(g==2?-20.f:-15.f);
      f.devices[1].azimuth_degrees=-f.devices[0].azimuth_degrees;
      f.devices[3].azimuth_degrees=-100.f;
      f.devices[4].azimuth_degrees=100.f;
    }
    if(g==4){
      f.devices[0].azimuth_degrees=-20;
      f.devices[1].azimuth_degrees=20;
      f.devices[3].azimuth_degrees=-97;
      f.devices[4].azimuth_degrees=97;
      f.device_count=7;
      for(int k=0;k<2;k++){
        f.devices[5+k]=f.devices[3+k];f.devices[5+k].id=6+k;
        f.devices[5+k].azimuth_degrees=k?147:-147;
        f.devices[5+k].channels[0].output_slot=10+k;
      }
    }
    void *ctx=FlexRenderer_newModule();
    printf("layout %d init %d\n",g,FlexRenderer_initModule(&f,256,ctx));
    float src[16][256]={{0}},dest[16][256]={{0}},*in[16],*out[16];
    for(int c=0;c<16;c++){src[c][c]=.25f; in[c]=src[c];out[c]=dest[c];}
    int result=FlexRenderer_calcModule(in,out,ctx);
    printf("count %d mode %d result %d\n",FlexRenderer_getValidOutputChannelNum(ctx),FlexRenderer_getMode(ctx),result);
    for(int c=0;c<16;c++){
      if(c!=0 && c!=1 && c!=2 && c!=6 && c!=7 && c!=10 && c!=11)continue;
      printf("out%02d ",c);
      for(int j=0;j<16;j++)if(dest[c][j]!=0)printf(" %d=%.4f",j,dest[c][j]*4.f);
      printf("\n");
    }
    FlexRenderer_endModule(ctx);
 }
}
