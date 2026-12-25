using System.Reflection;
using System.Security.Cryptography;
using System.Text.Json;
using Celeste;
using Microsoft.Xna.Framework;
using Monocle;
using J = System.Text.Json.JsonElement;

namespace FinderBridge;

public sealed partial class Bridge {
    const BindingFlags Members = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public | BindingFlags.DeclaredOnly;
    static readonly Dictionary<(Type,string),MemberInfo?> memberCache = new();

    static MemberInfo? Member(Type type,string name) {
        if (memberCache.TryGetValue((type,name),out var found)) return found;
        for(Type? t=type;t!=null;t=t.BaseType) {
            var m=(MemberInfo?)t.GetField(name,Members) ?? t.GetProperty(name,Members);
            if(m!=null) return memberCache[(type,name)]=m;
        }
        return memberCache[(type,name)]=null;
    }

    static object? Read(object o,string key) => Member(o.GetType(),key) switch {
        FieldInfo f => f.GetValue(o),
        PropertyInfo p when p.CanRead => p.GetValue(o),
        _ => null
    };

    static object? Value(object? v) => v switch {
        null => null, Vector2 xy => new[]{xy.X,xy.Y},
        Enum e => e.ToString(), Entity e => e.GetType().FullName,
        bool or string or byte or sbyte or short or ushort or int or uint or long or ulong => v,
        float a when float.IsFinite(a) => a, double b when double.IsFinite(b) => b,
        _ => null
    };

    static object? PathValue(object? v, string[] parts) {
        foreach(var key in parts) {
            if(v==null) break;
            v = Read(v,key);
        }
        return Value(v);
    }

    // Only expose data, not arbitrary references to engine objects. Finder uses
    // the same fields when testing whether two player states can be spliced.
    static bool DataField(Type t) =>
        t.IsPrimitive || t.IsEnum || t == typeof(Vector2) ||
        (Nullable.GetUnderlyingType(t) is Type inner && DataField(inner));
    static readonly HashSet<string> Fields =
        new[]{typeof(Player),typeof(Actor)}.SelectMany(t=>t.GetFields(Members))
        .Where(f=>!f.IsInitOnly && !f.Name.StartsWith('<') && DataField(f.FieldType))
        .Select(f=>f.Name).Concat(new[]{
            "Position","Speed","Facing","Dashes","Stamina","DashDir","AutoJump","AutoJumpTimer",
            "JustRespawned","StrawberryCollectResetTimer","StateMachine.State","movementCounter",
            "Input.Jump.bufferCounter","Input.Dash.bufferCounter","Input.CrouchDash.bufferCounter",
            "Input.Grab.bufferCounter"
        }).ToHashSet();

    static (object target,string name) PlayerMember(Player p,string key) {
        if(!Fields.Contains(key)) throw new ArgumentException("Not a writable player field: "+key);
        if(key=="StateMachine.State") return (p.StateMachine,"State");
        if(key.StartsWith("Input.")) {
            var button=key.Split('.')[1];
            return (button switch {
                "Jump" => Celeste.Input.Jump, "Dash" => Celeste.Input.Dash,
                "CrouchDash" => Celeste.Input.CrouchDash, "Grab" => Celeste.Input.Grab,
                _ => throw new ArgumentException(key)
            },"bufferCounter");
        }
        return (p,key);
    }

    static Dictionary<string,object?> PlayerFields(Player p) {
        var result=new Dictionary<string,object?>();
        foreach(string key in Fields) {
            var (target,name)=PlayerMember(p,key);
            var v=Read(target,name);
            if(v!=null || Member(target.GetType(),name)!=null) result[key]=Value(v);
        }
        result["Engine.FreezeTimer"]=Engine.FreezeTimer;
        return result;
    }

    static void Assign(object target,string name,J value) {
        var type=target.GetType();
        var m=Member(type,name) ?? throw new ArgumentException("No field "+name);
        var typ=m is FieldInfo field?field.FieldType:((PropertyInfo)m).PropertyType;
        var t=Nullable.GetUnderlyingType(typ) ?? typ;
        if(!DataField(typ))throw new ArgumentException(name);
        object? v=value.ValueKind==JsonValueKind.Null && t!=typ ? null :
            t==typeof(Vector2) ? new Vector2(value[0].GetSingle(),value[1].GetSingle()) :
            t.IsEnum ? Enum.Parse(t,value.GetString()!) : value.Deserialize(t);
        if (m is FieldInfo f) f.SetValue(target,v);
        else if (((PropertyInfo)m).CanWrite) ((PropertyInfo)m).SetValue(target,v);
        else throw new ArgumentException("Read-only field "+name);
    }

    static void Apply(J q) {
        if(q.TryGetProperty("set",out var set)) {
            var p=Madeline ?? throw new InvalidOperationException("No player");
            foreach(var entry in set.EnumerateObject()) {
                if(entry.Name=="Engine.FreezeTimer") {
                    Engine.FreezeTimer=entry.Value.GetSingle();
                    continue;
                }
                var (target,name)=PlayerMember(p,entry.Name);
                Assign(target,name,entry.Value);
            }
        }
        if(q.TryGetProperty("set_clock",out var clock)) {
            foreach(var entry in clock.EnumerateObject()) {
                if(entry.Name is not ("TimeActive" or "RawTimeActive")) throw new ArgumentException(entry.Name);
                Assign(Level,entry.Name,entry.Value);
            }
        }
    }

    static string EntityName(Entity e,int fallback=0) {
        string type=e.GetType().FullName!;
        return e.SourceData is {Level: { } room} d ? $"{type}@{room.Name}#{d.ID}" : $"{type}~{fallback}";
    }

    sealed class Watch {
        readonly Dictionary<string,string[][]> fields=new();
        readonly Dictionary<Entity,(List<object?[]> rows,string[][] keys)> active=new();
        public readonly Dictionary<string,List<object?[]>> Data=new();
        public bool Enabled=>fields.Count>0;
        public Watch(J q) {
            if(!q.TryGetProperty("track_fields",out var spec))return;
            foreach(var pair in spec.EnumerateObject()) {
                var keys=pair.Value.EnumerateArray().Select(v=>v.GetString()!.Split('.')).ToArray();
                if(keys.Any(path=>path.Length>6 || path.Any(k=>k.Length>80 || !k.All(c=>char.IsAsciiLetterOrDigit(c)||c=='_'))))
                    throw new ArgumentException("Invalid field path");
                fields[pair.Name]=keys;
            }
        }

        public void Record(int n,Level level) {
            if(!Enabled)return;
            foreach(var e in level.Entities) {
                if(!active.TryGetValue(e,out var target)) {
                    var t=e.GetType();
                    if(!fields.TryGetValue(t.Name,out var keys) && !fields.TryGetValue(t.FullName!,out keys))continue;
                    var name=EntityName(e,active.Count);
                    if(!Data.TryGetValue(name,out var rows)) Data[name]=rows=new();
                    active[e]=target=(rows,keys);
                }
                object?[] row=new object?[3+target.keys.Length];
                row[0]=n; row[1]=e.X; row[2]=e.Y;
                for(int i=0;i<target.keys.Length;i++)
                    row[i+3]=PathValue(e,target.keys[i]);
                target.rows.Add(row);
            }
        }
    }
    static string Hash(object o) =>
        Convert.ToHexString(SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(o)));

    static void Extra(J q,Player? p,Level level,Dictionary<string,object?> r,Watch w) {
        if(w.Enabled) r["tracked"]=w.Data;
        if(Flag(q,"clock"))r["clock"]=new {level.TimeActive,level.RawTimeActive};
        var digest=Flag(q,"digest");
        var player=p!=null && (Flag(q,"player") || digest) ? PlayerFields(p):null;
        if(Flag(q,"player"))r["player"]=player;
        if(!digest)return;
        var world=new List<object?>();
        foreach(var e in level.Entities)
            if(e is not Player) world.Add(new object?[]{EntityName(e),e.X,e.Y,e.Collidable,e.Active,e.Visible});
        string dp=Hash(player ?? new()), dw=Hash(new{room=level.Session.Level,world});
        r["digestPlayer"]=dp;
        r["digestWorld"]=dw;
        // Include the replay history. The visible entity projection alone cannot
        // establish identity of hidden PRNG state, timers and active coroutines.
        r["digest"]=Hash(new{current,history=activePrefix,player=dp,world=dw,
            inputs=q.GetProperty("inputs"),set=q.TryGetProperty("set",out var s)?s:(J?)null,
            clock=q.TryGetProperty("set_clock",out var c)?c:(J?)null,count=r["count"]});
    }
}
