/* JBL 1300X MK2-processing companion. Interleaved float32 at 48 kHz.
   Use only the pinned MK2 audio stages. There is no driver/calibration output. */
#include "blocks.h"
#include "flex.h"
#include "stereo.h"
#include "comfort.h"
#include <fcntl.h>
#include <sys/resource.h>
#include <sys/types.h>
#include <grp.h>

static const int slots[12]={0,1,2,3,10,11,6,7,12,13,14,15}; // 7.1, then top front and top back pairs
static const int out_slots[6]={0,1,2,3,6,7};
typedef struct {float s[8];} Frame;
#include "pair_detail.h"
static int output_ch=6;
static float packed[N*8];
static float raw[N*12], original[16][N], rendered[16][N];
static Frame pending[N],out[N];
static float limit_gain=1.0f,previous_bound=1.f;
static unsigned long blocks,limited;
static float min_gain=1.f,max_gain=1.f;
static int output(FILE *pcm,int count,int pending_count){
    // One aligned 256-frame look-ahead, one envelope for all channels.
    float peak=0.f;
    for(int i=0;i<count;i++)for(int c=0;c<output_ch;c++){
        float x=out[i].s[c];
        if(!isfinite(x)||fabsf(x)>16.f){fprintf(stderr,"Invalid sample\n");exit(16);}
        peak=fmaxf(peak,fabsf(x));
    }
    float bound=peak>.79f?.79f/peak:1.f;
    if(bound<1.f)limited++;
    if(pending_count){
        float g0=fminf(limit_gain,previous_bound);
        float g1=fminf(bound,fminf(previous_bound,g0+0.034f*(1.f-g0)));
        for(int i=0;i<pending_count;i++){
            float g=g0+(g1-g0)*((i+1.f)/pending_count);
            for(int c=0;c<output_ch;c++)packed[i*output_ch+c]=pending[i].s[c]*g;
        }
        if(fwrite(packed,sizeof(float)*output_ch,pending_count,pcm)!=(size_t)pending_count)exit(17);
        limit_gain=g1;
    }
    previous_bound=bound;
    memcpy(pending,out,count*sizeof(Frame));
    return count;
}
// A single byte (1..32) from the playback owner can change the *detector*
// reference. It never writes the speaker's master volume.
static int control_pipe(void){
    const char *value=getenv("JBL_LEVEL_PIPE");
    if(!value)return -1;
    int input=0;
    for(;*value;++value){
        if(*value<'0'||*value>'9')return -1;
        input=input*10+(*value-'0');
        if(input>65535)return -1;
    }
    if(input<3)return -1;
    int flags=fcntl((int)input,F_GETFL);
    if(flags<0||fcntl((int)input,F_SETFL,flags|O_NONBLOCK)<0)return -1;
    return (int)input;
}
static void follow_volume(Blocks *b,int ctl,int *step,float *scale,int voice,int details){
    if(ctl<0||!b->core)return;
    unsigned char data[64];
    if((blocks&7U)==0){
        ssize_t n=read(ctl,data,sizeof(data));
        if(n>0){
            int next=data[n-1];
            if(next>=1 && next<=32 && next!=*step){
                *step=next;
                if(details)b->parameter(b->core,0x63,step);
            }
        }
    }
    if(voice){
        float target=expf(-.11513f*volume_db[*step]);
        if(target!=*scale){
            // Slew the analysis reference by at most 0.25 dB per block.
            *scale=fminf(*scale*1.02920053f,fmaxf(*scale*.97162795f,target));
            b->parameter(b->core,0x58,scale);
        }
    }
}
static int rear_slot(int k){
    return k==6||k==7||k==10||k==11||k==14||k==15;
}
static float voice_detail(Blocks *b,int voice,int details,int rear_only,float comp){
    float g=1.f;
    if(details){
        for(int k=0;k<16;k++){
            if(rear_only&&!rear_slot(k))memset(b->bus[k],0,N*sizeof(float));
            else memcpy(b->bus[k],original[k],N*sizeof(float));
        }
        b->sense_fn(b->sense,b->bus,N);
        g=b->bus[32][0];
        if(!isfinite(g) || g<.85f || g>1.59f){fprintf(stderr,"Gain guard\n");exit(12);}
        max_gain=fmaxf(max_gain,g); min_gain=fminf(min_gain,g);
    }
    if(voice){
        // Emulate the MK2's preceding volume reduction in the detector path.
        for(int k=0;k<16;k++)for(int i=0;i<N;i++)b->bus[k][i]=original[k][i]/comp;
        b->voc_fn(b->voc,b->bus,N);
    }
    for(int k=0;k<16;k++)if(k!=3&&(!rear_only||rear_slot(k)))for(int i=0;i<N;i++)
        original[k][i]=g*(voice?b->bus[16+k][i]*comp:original[k][i]);
    return g;
}
// A second, isolated AudioSense instance listens only to the rendered surrounds.
// Remove the program gain from its detector input. Pick the larger gain for the
// pair(s) instead of cascading two boosts. Preserve the spatial balance within
// those pairs and the existing linked limiter across all channels.
static float independent_surrounds(Blocks *rear,float program){
    for(int k=0;k<16;k++)memset(rear->bus[k],0,N*sizeof(float));
    for(int c=4;c<output_ch;c++){
        int slot=output_ch==8?slots[c]:out_slots[c];
        for(int i=0;i<N;i++)rear->bus[slot][i]=out[i].s[c]/program;
    }
    rear->sense_fn(rear->sense,rear->bus,N);
    float own=rear->bus[32][0];
    if(!isfinite(own)||own<.85f||own>1.59f){fprintf(stderr,"Surround gain guard\n");exit(12);}
    float extra=fmaxf(program,own)/program;
    if(extra>1.f)for(int i=0;i<N;i++)for(int c=4;c<output_ch;c++)out[i].s[c]*=extra;
    return extra;
}
static void render_mix(void *fx,int wide,int mono,int eight){
    if(fx){
        float *src[16], *dst[16];
        for(int k=0;k<16;k++){src[k]=original[k];dst[k]=rendered[k];}
        static float silence[N];
        src[3]=silence;
        if(FlexRenderer_calcModule(src,dst,fx)!=(wide?output_ch-1:0))exit(19);
    }
    for(int i=0;i<N;i++){
        float *o=out[i].s;
        if(output_ch==8){
            for(int c=0;c<8;c++)o[c]=(wide&&c!=3)?rendered[slots[c]][i]:original[slots[c]][i];
            continue;
        }
        for(int c=0;c<6;c++)o[c]=original[out_slots[c]][i];
        if(wide){
            for(int c=0;c<6;c++)if(c!=3)o[c]=rendered[out_slots[c]][i];
        }else if(fx){
            // MK2 Flex stereo fold (no LFE), followed by undocked mixer gains.
            const float half=0.5011872053146362f,leak=1e-5f;
            float left=.62f*rendered[0][i], right=.62f*rendered[1][i];
            o[4]=mono?half*(left+right):left+leak*right;
            o[5]=mono?half*(left+right):right+leak*left;
        }else if(eight){
            for(int c=0;c<2;c++)o[4+c]=.70710678f*(original[6+c][i]+original[10+c][i]);
        }
    }
}
int main(int argc,char **argv){
    if(argc<3 || argc>5)return 10;
    const char *layout=argc>=4?argv[3]:"6";
    const int channels=!strcmp(layout,"2")?2:!strcmp(layout,"6")?6:!strcmp(layout,"8")?8:
                       !strcmp(layout,"10")?10:!strcmp(layout,"12")?12:0;
    if(!channels)return 10;
    const int eight=channels>=8;
    const int mono=!strcmp(argv[1],"room-mono"),stereo=!strcmp(argv[1],"room-stereo");
    const int enhanced_rear=!strcmp(argv[1],"surround-plus");
    const int plus=enhanced_rear||!strcmp(argv[1],"cinema-plus");
    const int night=!strcmp(argv[1],"night-cinema");
    const int rear=!strcmp(argv[1],"rear-clarity");
    const int bass=!strcmp(argv[1],"bass-focus");
    const int wide=plus||!strcmp(argv[1],"wide");
    const int voice=plus||night||!strcmp(argv[1],"clear")||!strcmp(argv[1],"voice");
    const int details=plus||night||rear||!strcmp(argv[1],"clear")||!strcmp(argv[1],"details");
    if(!mono&&!stereo&&!voice&&!details&&!wide&&!bass)return 10;
    if(argc==5){
        if(strcmp(argv[4],"8")||!eight||mono||stereo)return 10;
        output_ch=8;
    }
    int vol=0;if(strlen(argv[2])>2)return 10;for(char *p=argv[2];*p;p++){if(*p<48||*p>57)return 10;vol=10*vol+*p-48;}
    if(vol<1||vol>32)return 10;
    struct rlimit r={0,0};setrlimit(RLIMIT_CORE,&r);
    int fd=dup(1);if(fd<0||dup2(2,1)<0)return 11;FILE *pcm=fdopen(fd,"wb");if(!pcm)return 11;
    setbuf(stdout,NULL);
    // Each 256-frame reply unblocks one timestamped request from the Kodi filter.
    setbuf(pcm,NULL);
    if(geteuid()==0 && (setgroups(0,NULL)||setgid(65534)||setuid(65534)))return 14;
    int control=control_pipe();
    Blocks b={0};
    if(voice||details){
        int result=open_blocks(&b,(unsigned)vol,voice,details);
        if(result){fprintf(stderr,"DSP setup error %d\n",result);return 20+result;}
    }
    Blocks surround_sense={0};
    float strongest_extra=1.f;
    if(enhanced_rear){
        int result=open_blocks(&surround_sense,(unsigned)vol,0,1);
        if(result||b.core==surround_sense.core||b.sense==surround_sense.sense||
           b.bus==surround_sense.bus){fprintf(stderr,"Independent surround DSP unavailable\n");return 26;}
    }
    PairDetail pairs={0};
    const int split_pairs=enhanced_rear && output_ch==8;
    if(split_pairs && pair_open(&pairs,(unsigned)vol,&b,&surround_sense)){
        fprintf(stderr,"Independent pair DSP unavailable\n");return 27;
    }
    void *fx=NULL;
    struct flex_group geometry=wide?surround_group:stereo_group;
    if(wide||mono||stereo){
        if(wide){
            geometry.devices[0].azimuth_degrees=-20.f;
            geometry.devices[1].azimuth_degrees=20.f;
            geometry.devices[3].azimuth_degrees=-100.f;
            geometry.devices[4].azimuth_degrees=100.f;
        }
        if(wide&&output_ch==8){
            geometry.devices[3].azimuth_degrees=-97;
            geometry.devices[4].azimuth_degrees=97;
            geometry.device_count=7;
            for(int k=0;k<2;k++){
                geometry.devices[5+k]=geometry.devices[3+k];
                geometry.devices[5+k].id=6+k;
                geometry.devices[5+k].azimuth_degrees=k?147:-147;
                geometry.devices[5+k].channels[0].output_slot=10+k;
            }
        }
        fx=FlexRenderer_newModule();
        if(!fx||FlexRenderer_initModule(&geometry,N,fx)!=0||
           FlexRenderer_getMode(fx)!=(int)geometry.mode||FlexRenderer_getValidOutputChannelNum(fx)!=(wide?output_ch-1:2))return 18;
    }
    float comp=expf(-.11513f*volume_db[vol]);
    int held=0;
    Stereo51 source_stereo={0};
    ComfortState comfort={0};
    while(1){
        size_t samples=fread(raw,sizeof(float),N*channels,stdin);
        if(!samples)break;
        if(samples%channels)return 15;
        size_t frames=samples/channels;
        memset(original,0,sizeof(original));
        for(size_t i=0;i<samples;i++)if(!isfinite(raw[i])||fabsf(raw[i])>8.f)return 15;
        if(channels==2 && (voice||wide||rear)){
            float *planes[6]={original[0],original[1],original[2],original[3],original[6],original[7]};
            stereo51_process(&source_stereo,raw,frames,planes);
        }else{
            for(unsigned i=0;i<frames;i++)for(int j=0;j<channels;j++)
                original[eight?slots[j]:out_slots[j]][i]=raw[channels*i+j];
        }
        int previous_vol=vol;
        follow_volume(&b,control,&vol,&comp,voice,details);
        if(enhanced_rear&&vol!=previous_vol)
            surround_sense.parameter(surround_sense.core,0x63,&vol);
        if(split_pairs&&vol!=previous_vol)pair_volume(&pairs,vol);
        float program=(voice||details)?voice_detail(&b,voice,details,rear,comp):1.f;
        // The HDMI PCM link has eight destinations. Preserve the extra decoded feeds
        // through VOC/AudioSense. Fold heights before 2D VBAP, which otherwise drops them.
        // Flex stereo has native height weights already and receives all planes.
        if(channels>8 && !mono && !stereo){
            for(unsigned i=0;i<frames;i++)for(int c=0;c<channels-8;c++){
                int slot=c<2?c:8+c;
                original[slot][i]=.866025404f*original[slot][i]+.5f*original[12+c][i];
                original[12+c][i]=0;
            }
        }
        render_mix(fx,wide,mono,eight);
        if(enhanced_rear){
            float common=independent_surrounds(&surround_sense,program);
            strongest_extra=fmaxf(strongest_extra,common);
            if(split_pairs)pair_process(&pairs,out,common*program);
        }
        if(rear||enhanced_rear||night||bass){
            for(size_t i=0;i<frames;i++){
                float *s=out[i].s;
                if(rear||enhanced_rear)comfort_rear_clarity(&comfort,s,output_ch);
                if(bass)comfort_bass_focus(&comfort,s,output_ch);
                if(night)comfort_night_cinema(&comfort,s,output_ch);
            }
        }
        held=output(pcm,frames,held);
        ++blocks;
    }
    output(pcm,0,held);
    if(split_pairs){
        fprintf(stderr,"Largest pair ratios back %.6f side %.6f\n",1.f+pairs.strongest[0],1.f+pairs.strongest[1]);
        pair_close(&pairs);
    }
    if(surround_sense.core){
        fprintf(stderr,"Largest surround adjustment over program %.6f\n",strongest_extra);
        close_blocks(&surround_sense);
    }
    if(b.core)close_blocks(&b);
    if(fx)FlexRenderer_endModule(fx);
    fprintf(stderr,"mode=%s inputs=%d outputs=%d frames_per_block=%d blocks=%lu min_gain=%.5f max_gain=%.5f limited=%lu\n",argv[1],channels,output_ch,N,blocks,min_gain,max_gain,limited);
    return ferror(stdin)||fclose(pcm);
}
