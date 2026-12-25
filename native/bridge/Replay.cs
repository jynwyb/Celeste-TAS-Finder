using Celeste;
using Microsoft.Xna.Framework;
using Monocle;
using TAS;
using TAS.Input;
using J = System.Text.Json.JsonElement;

namespace FinderBridge;

public sealed partial class Bridge {
    static bool Flag(J q,string key,bool fallback=false) =>
        q.TryGetProperty(key,out var v) ? v.GetBoolean() : fallback;
    static readonly string[] States = {
        "Normal","Climb","Dash","Swim","Boost","RedDash","HitSquash","Launch","Pickup","DreamDash",
        "SummitLaunch","Dummy","IntroWalk","IntroJump","IntroRespawn","IntroWakeUp","BirdDashTutorial",
        "Frozen","ReflectionFall","StarFly","TempleFall","CassetteFly","Attract","IntroMoonJump","FlingBird",
        "IntroThinkForABit","IntroCar","IntroCarFall"
    };
    static object[] Frame(int frame, Player? p) {
        if(p==null) return new object[]{frame};
        var rem=(Vector2)Read(p,"movementCounter")!;
        int st=p.StateMachine.State;
        return new object[]{frame,p.X+(double)rem.X,p.Y+(double)rem.Y,p.Speed.X,p.Speed.Y,
            st>=0 && st<States.Length ? States[st] : st.ToString(),p.Dashes,(bool)Read(p,"onGround")! ? 1:0};
    }
    // scan.py and gate.py request many points on the same input sequence.
    // Confirm every control, including stick values, before sharing a replay.
    static bool TrySamplePoints(J batch,out int[] points) {
        int n=batch.GetArrayLength();
        points=new int[n];
        if(n<2)return false;
        foreach(var q in batch.EnumerateArray()) {
            if(!q.TryGetProperty("rows",out var rows) || rows.ValueKind!=System.Text.Json.JsonValueKind.String ||
               rows.GetString()!="last" || !Flag(q,"player") || Flag(q,"stop_on_death",true) ||
               Flag(q,"stop_on_room",true) || Flag(q,"stop_on_cutscene",true) ||
               q.EnumerateObject().Any(v=>v.Name is not ("inputs" or "rows" or "player" or "stop_on_death"
                                                         or "stop_on_room" or "stop_on_cutscene")))
                return false;
        }
        var all=Controls(batch[n-1].GetProperty("inputs")).ToArray();
        for(int j=0;j<n-1;j++) {
            int at=0;
            foreach(var input in Controls(batch[j].GetProperty("inputs"))) {
                if(at>=all.Length || !ReferenceEquals(input,all[at++]))return false;
            }
            if(j>0 && at<points[j-1])return false;
            points[j]=at;
        }
        points[n-1]=all.Length;
        return true;
    }

    static IEnumerable<InputFrame?> Run(J q, Action<object> reply, int[]? points=null) {
        var rows=new List<object[]>();
        var times=new List<long>();
        var events=new List<object[]>();
        var watch=new Watch(q);
        var causes=new List<object[]>();
        bool last=false;
        int from=1;
        if(q.TryGetProperty("rows",out var mode)) {
            last=mode.ValueKind==System.Text.Json.JsonValueKind.String && mode.GetString()=="last";
            if(!last) from=mode.GetInt32();
        }
        bool stopDeath=Flag(q,"stop_on_death",true), stopRoom=Flag(q,"stop_on_room",true);
        bool stopCutscene=Flag(q,"stop_on_cutscene",true), time=Flag(q,"time");
        Apply(q);
        var initial=Level;
        long origin=initial.Session.Time, delta=0;
        long fileOrigin=FileTime, lastFile=fileOrigin;
        long chapter=origin;
        bool outside=false, terminal=false, finish=Flag(q,"finish");
        int count=0;
        string room=initial.Session.Level;
        string stop="done", detail="";
        bool transition=initial.Transitioning, scene=initial.InCutscene, heart=initial.Session.HeartGem;
        bool dead=Madeline?.Dead??false;
        Player? player=Madeline;
        int nextPoint=0;
        void Sample(bool final=false) {
            if(points==null)return;
            while(nextPoint<points.Length && (final || points[nextPoint]==count)) {
                var sample=new Dictionary<string,object?> {
                    ["ok"]=true,["count"]=count,
                    ["frames"]=count==0?Array.Empty<object[]>():new[]{Frame(count,player)},
                    ["events"]=events.ToArray(),["room"]=room,["terminal"]=terminal,
                    ["transitioning"]=transition,["stop"]=stop,["detail"]=detail
                };
                if(Engine.Scene is Level sampleLevel) Extra(q,player,sampleLevel,sample,watch);
                reply(sample);
                nextPoint++;
            }
        }
        foreach(var input in Controls(q.GetProperty("inputs"))) {
            Sample();
            foreach(var k in Drive(input)) yield return k;
            count++;
            if(!Manager.Running) throw new InvalidOperationException("Playback interrupted by CelesteTAS");
            if(SaveData.Instance!=null) lastFile=FileTime;
            if(Engine.Scene is not Level level) {
                // Manual return to the map and re-entry. CelesteTAS pauses the
                // input counter itself for asynchronous loading.
                if(!outside) events.Add(new object[]{count,terminal?"finish":"exit",room});
                outside=true;
                player=null;
                if(!last && count>=from) {
                    rows.Add(Frame(count,null));
                    if(time) times.Add(delta);
                }
                continue;
            }
            if(outside) {
                origin=-delta;
                outside=false;
                transition=false;
                heart=level.Session.HeartGem;
                reentered=true;
            }
            player=Madeline;
            chapter=level.Session.Time;
            delta=chapter-origin;
            if(!last && count>=from) {
                rows.Add(Frame(count,player));
                if(time) times.Add(delta);
            }
            watch.Record(count,level);
            if(terminal) continue;
            bool nowDead=player?.Dead==true || (player==null && level.Entities.FindFirst<PlayerDeadBody>()!=null);
            if((nowDead && !dead) || (deathType!=null && !dead)) {
                if(scripted) {
                    events.Add(new object[]{count,"scripted_death",deathType??"Celeste.Player"});
                } else {
                    events.Add(new object[]{count,"death",room});
                    causes.Add(new object[]{count,"Die",deathType??"Celeste.Player",deathId??""});
                    if(stopDeath) {stop="death";detail=room;break;}
                }
            }
            dead=nowDead;
            bool entering=level.Transitioning && !transition;
            if(reentered) {
                room=level.Session.Level;
                events.Add(new object[]{count,"reenter",room});
            }
            if(entering) events.Add(new object[]{count,"room",destination??level.Session.Level});
            if(room!=level.Session.Level) {
                room=level.Session.Level;
                if(!reentered && !level.Transitioning && !transition) {
                    // A teleport can skip the standard TransitionRoutine.
                    events.Add(new object[]{count,"room",room});
                    events.Add(new object[]{count,"entered",room});
                    if(stopRoom) { stop="room"; detail=room; break; }
                }
            }
            if(transition && !level.Transitioning)
                events.Add(new object[]{count,"entered",level.Session.Level});
            transition=level.Transitioning;
            if(entering && stopRoom) { stop="room"; detail=destination??room;room=detail; break; }
            if(!heart && level.Session.HeartGem) {
                heart=true;
                events.Add(new object[]{count,"heart","Celeste.HeartGem"});
            }
            if(level.Completed || level.TimerStopped || (stopCutscene && level.InCutscene && !scene)) {
                terminal=level.Completed || level.TimerStopped;
                stop="cutscene";
                detail=heart?"Celeste.HeartGem":level.Completed?"Celeste.Level.Complete":"Celeste.Level.Cutscene";
                if(!terminal || !finish) break;
                events.Add(new object[]{count,"timer_stop",detail});
            }
            scene=level.InCutscene;
        }
        if(outside && !terminal) {
            stop="save_quit";
            detail=Engine.Scene.GetType().FullName!;
        }
        if(points!=null) {Sample(true);yield break;}
        if(last && count>0) { rows.Add(Frame(count,player)); if(time) times.Add(delta); }
        var r=new Dictionary<string,object?> {
            ["ok"]=true,["count"]=count,["frames"]=rows,["events"]=events,["room"]=room,
            ["terminal"]=terminal,["transitioning"]=transition,["stop"]=stop,["detail"]=detail
        };
        if(Flag(q,"death_cause"))r["deathCauses"]=causes;
        if(time) {
            r["time"]=delta; r["times"]=times;
            r["fileTime"]=lastFile; r["fileDelta"]=lastFile-fileOrigin;
            r["chapterTime"]=chapter;
        }
        if(Engine.Scene is Level end) Extra(q,player,end,r,watch);
        reply(r);
    }
}
