/* Isolated audio measurement utility. No mixer, soundcard or network access. */
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <unistd.h>
#include <string.h>
#include <math.h>
typedef struct { unsigned rate,format,channels; } audio_fmt;
extern void *hm_dsp_prepp_init(const audio_fmt*,const audio_fmt*,unsigned);
extern void hm_dsp_prepp_deinit(void*);
extern int hm_dsp_prepp_set_parameter(void*,const uint32_t*,unsigned);
extern void hm_dsp_prepp_process(void*,void*,void*,unsigned);
static void send_param(void *ctx, unsigned id, const void *body,unsigned count) {
    uint32_t words[40]={0};
    if(!count || count>37) abort();
    words[0]=(id<<12)|(count-1);
    words[1]=0x001c001c;
    memcpy(words+2,body,count*4);
    uint8_t *p=(uint8_t*)words;
    unsigned trailer=0;
    for(unsigned j=0;j<(count+2)*4;j++)trailer^=p[j] | (j<8 ? p[j]<<8:0);
    words[2+count]=trailer;
    int r=hm_dsp_prepp_set_parameter(ctx,words,3+count);
    fprintf(stderr,"command %02x result %d\n",id,r);
}
#define BLOCK 256
static int32_t in[4096*16] __attribute__((aligned(32)));
static int32_t out[4096*16] __attribute__((aligned(32)));
int main(int argc,char **argv){
 int output=dup(1);
 dup2(2,1);
 setbuf(stdout,NULL);
 audio_fmt fmt={48000,1,16};
 void *ctx=hm_dsp_prepp_init(&fmt,&fmt,0);
 if(!ctx){fprintf(stderr,"No context\n");return 1;}
 unsigned *ad=((unsigned**)ctx)[2];
 fprintf(stderr,"adapter words:");for(unsigned j=0;j<10;j++) fprintf(stderr," %08x",ad[j]);fprintf(stderr,"\n");
 fprintf(stderr,"adapter method5 %x base %x\n",(*(unsigned**)ad)[5], *(unsigned*)ctx-0x3ae00);
 unsigned voice=argc>1?atoi(argv[1]):0,details=argc>2?atoi(argv[2]):0,step=6;
 if(argc>1) {
    send_param(ctx,0x57,&voice,1);
    send_param(ctx,0x5e,&details,1);
    send_param(ctx,0x63,&step,1);
 }
 unsigned blocks=0;
 FILE* f=fdopen(output,"wb");
 while(1){
   size_t frames=fread(in,sizeof(int32_t)*16,BLOCK,stdin);
   if(!frames)break;
   memset(in+frames*16,0,(BLOCK-frames)*64);
   memset(out,0,BLOCK*64);
   hm_dsp_prepp_process(ctx,in,out,BLOCK);
   if(fwrite(out,64,frames,f)!=frames) return 2;
   blocks++;
 }
 fprintf(stderr,"%u blocks\n",blocks);
 hm_dsp_prepp_deinit(ctx);
 return fclose(f);
}
