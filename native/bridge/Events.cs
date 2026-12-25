using Celeste;
using Microsoft.Xna.Framework;
using Monocle;
using TAS;
using TAS.Input;
using System.Collections;
using System.Reflection;

namespace FinderBridge;

public sealed partial class Bridge {
    static string? destination;
    static Entity? contact;
    static string? deathType,deathId;
    static int wipe;
    static bool reentered, scripted;
    static readonly FieldInfo QuitPressed = typeof(TAS.Input.Commands.SaveAndQuitReenterCommand)
        .GetField("justPressedSnQ", BindingFlags.NonPublic|BindingFlags.Static)!;

    static IEnumerator Transition(On.Celeste.Level.orig_TransitionRoutine orig, Level level,
                                   LevelData next, Vector2 direction) {
        destination=next.Name;
        return orig(level,next,direction);
    }

    static bool Check(On.Celeste.PlayerCollider.orig_Check orig,PlayerCollider collider, Player p) {
        var previous=contact;
        contact=collider.Entity;
        try { return orig(collider,p); }
        finally {contact=previous;}
    }

    static PlayerDeadBody Die(On.Celeste.Player.orig_Die orig,Player player,Vector2 direction,
                              bool evenIfInvincible,bool registerDeathInStats) {
        var body=orig(player,direction,evenIfInvincible,registerDeathInStats);
        if(body!=null) {
            scripted=!registerDeathInStats;
            deathType=contact?.GetType().FullName ?? "Celeste.Player";
            deathId=contact!=null?EntityName(contact):"";
        }
        return body!;
    }

    // CelesteTAS owns the real menu/reload procedure. Finder represents the
    // command as 31 blank controls; the overworld and loading aren't plan frames.
    static IEnumerable<InputFrame?> Drive(InputFrame input) {
        destination=null; deathType=null; deathId=null; reentered=false; scripted=false;
        if(wipe==0) {
            yield return input;
            if(Tas.Inputs.Count>First+Pad && (bool)QuitPressed.GetValue(null)!) wipe=31;
            yield break;
        }
        if(!ReferenceEquals(input,Key(""))) throw new InvalidOperationException("A save/quit wipe requires 31 neutral controls");
        int target=First+Pad+(32-wipe);
        Tas.CurrentFrameInTas=target-1;
        do {yield return null;} while(Tas.CurrentFrameInTas<target);
        if(--wipe==0) {
            int wait=0;
            while(Tas.CurrentFrameInTas<Tas.Inputs.Count-1 || Engine.Scene is not Celeste.Level) {
                if(++wait>30000) throw new InvalidOperationException("Save/quit reentry timed out");
                yield return null;
            }
            reentered=true;
        }
    }
}
