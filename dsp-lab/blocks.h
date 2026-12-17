/* Native, isolated 256-frame audio stages for the pinned 26.33.11.83.00 ELF only. */
#pragma once
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <unistd.h>
#include <math.h>
#include <string.h>
#include <dlfcn.h>
#include <stdbool.h>
#define N 256
typedef struct {
    void *lib;
    uint32_t *core,*sense,*voc;
    float **bus;
    void (*release)(void *);
    void (*sense_fn)(void *,float **,int);
    void (*voc_fn)(void *,float **,int);
    int (*parameter)(void *,unsigned,const void*);
} Blocks;
static const float volume_db[33]={-100,-68,-64.5,-61,-57.5,-54,-50.5,-47,-43.5,-40.5,-37.5,-35,-32.5,-30,-28,-26,-24,-22,-20,-18,-16,-14,-12,-10,-8,-7,-6,-5,-4,-3,-2,-1,0};
static int open_blocks(Blocks *b,unsigned volume,int use_voice,int use_details){
    if(volume>32)return 1;
    b->lib=dlopen("libharman_dsp_prepp.so",RTLD_NOW|RTLD_LOCAL);
    if(!b->lib){fprintf(stderr,"Cannot load audio stages\n");return 2;}
    uintptr_t init=(uintptr_t)dlsym(b->lib,"hm_dsp_prepp_init");
    if(!init || (uintptr_t)dlsym(b->lib,"hm_dsp_prepp_process")-init!=0x180)return 3;
    uintptr_t base=init-0x77c8;
    uint32_t *(*create)(const int*,const int*)=(void *)(base+0x20d04);
    b->release=(void *)(base+0x20a64);
    b->sense_fn=(void *)(base+0x1f22c);
    b->voc_fn=(void *)(base+0x1e7e0);
    b->parameter=(void *)(base+0x22054);
    const int desc[3]={48000,2,16};
    b->core=create(desc,desc);
    if(!b->core||b->core[0]!=(uintptr_t)b->core||b->core[0x8e7c/4]!=0x4828abc3U||b->core[7]!=36||b->core[0x806c/4]!=N)return 4;
    b->sense=(void *)b->core[0x8e60/4];
    b->voc=(void *)b->core[0x8e64/4];
    b->bus=(float**)b->core[8];
    if(!b->sense || !b->voc || b->sense[1]!=16||b->voc[0]!=N||b->voc[9]!=16||b->voc[10]!=2)return 5;
    float unity=1.0f,comp=expf(-0.11513f*volume_db[volume]);
    fprintf(stderr,"AudioSense and VOC initialized, volume %u, scale %.4g\n",volume,comp);
    b->parameter(b->core,0x57,&use_voice);
    b->parameter(b->core,0x58,&comp);
    b->parameter(b->core,0x5e,&use_details);
    b->parameter(b->core,0x5f,&unity);
    b->parameter(b->core,0x63,&volume);
    return 0;
}
static void close_blocks(Blocks *b){b->release(b->core);dlclose(b->lib);}
