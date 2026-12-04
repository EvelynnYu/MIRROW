"""Run the 8 validation test cases through the scoring engine."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from lolita_wardrobe.scoring.engine import score_outfit


def mk(**kw):
    defaults = {
        "id": "x", "name": None, "description": None, "category": "JSK",
        "image_path": None, "primary_color": None, "secondary_color": None,
        "pattern_colors": [], "style_tags": [], "temperature_score": None,
        "sleeve_length": None, "sleeve_style": None,
        "visual_weight": None, "is_transparent_or_crop": False,
        "skirt_length": None, "thickness": None, "saturation": None,
        "fabric_type": None, "pattern_element": None, "pattern_atmosphere": None,
        "heel_height": None, "toe_shape": None, "shoe_element": None,
        "accessory_type": None, "wear_preferences": None,
        "created_at": "", "updated_at": "",
    }
    defaults.update(kw)
    return defaults


tests = []

# Case 1: Sweet OP alone (spring)
tests.append(("Sweet OP alone (spring 18C)", [
    mk(category="OP", name="Pink OP", primary_color="粉", secondary_color="白",
       style_tags=["甜美"], temperature_score=3, visual_weight="中",
       sleeve_length="短袖", sleeve_style="小姬袖", skirt_length="中裙",
       thickness="薄", fabric_type="纯色", saturation="中"),
    mk(category="鞋", name="White shoes", primary_color="白",
       temperature_score=2, saturation="低"),
], 18, 8))

# Case 2: Classic JSK + blouse
tests.append(("Classic JSK+blouse (spring 18C)", [
    mk(category="JSK", name="Navy JSK", primary_color="蓝", style_tags=["优雅"],
       temperature_score=5, visual_weight="低", skirt_length="中裙",
       thickness="中", fabric_type="纯色", saturation="中"),
    mk(category="衬衫", name="White blouse", primary_color="白", style_tags=["优雅"],
       temperature_score=3, visual_weight="高", sleeve_length="长袖",
       sleeve_style="小姬袖", thickness="薄", fabric_type="纯色", saturation="低"),
    mk(category="鞋", name="Brown shoes", primary_color="棕",
       temperature_score=2, saturation="低"),
], 18, 8))

# Case 3: Gothic JSK + inner + coat (winter)
tests.append(("Gothic JSK+inner+coat (winter 2C)", [
    mk(category="JSK", name="Black JSK", primary_color="黑", style_tags=["哥特"],
       temperature_score=6, visual_weight="高", skirt_length="长裙",
       thickness="中", fabric_type="柄图", saturation="低"),
    mk(category="内搭", name="Black inner", primary_color="黑", style_tags=["哥特"],
       temperature_score=2, visual_weight="高", sleeve_length="长袖",
       sleeve_style="窄型袖", thickness="薄", fabric_type="纯色",
       is_transparent_or_crop=True, saturation="低"),
    mk(category="外套", name="Black coat", primary_color="黑", style_tags=["哥特"],
       temperature_score=8, sleeve_length="长袖", sleeve_style="窄袖",
       thickness="厚", fabric_type="纯色", saturation="低"),
    mk(category="鞋", name="Black shoes", primary_color="黑",
       temperature_score=3, saturation="低"),
], 2, -4))

# Case 4: SK + shirt + outer (spring)
tests.append(("SK+shirt+outer (spring 18C)", [
    mk(category="SK", name="Sax SK", primary_color="蓝", style_tags=["甜美"],
       temperature_score=4, visual_weight="低", skirt_length="中裙",
       thickness="中", fabric_type="纯色", saturation="中"),
    mk(category="衬衫", name="White shirt", primary_color="白", style_tags=["甜美"],
       temperature_score=2, visual_weight="中", sleeve_length="长袖",
       sleeve_style="小姬袖", thickness="薄", fabric_type="纯色", saturation="低"),
    mk(category="外搭", name="Beige cardigan", primary_color="棕",
       style_tags=["优雅"], temperature_score=3, visual_weight="高",
       sleeve_length="长袖", sleeve_style="常规袖", thickness="薄",
       fabric_type="纯色", saturation="低"),
    mk(category="鞋", name="White shoes", primary_color="白",
       temperature_score=2, saturation="低"),
], 18, 8))

# Case 5: Inner + SK (FATAL)
tests.append(("Inner + SK (FATAL)", [
    mk(category="内搭", name="Black sheer inner", primary_color="黑",
       temperature_score=1, visual_weight="高", is_transparent_or_crop=True,
       saturation="低"),
    mk(category="SK", name="Red plaid SK", primary_color="红", style_tags=["甜美"],
       temperature_score=5, visual_weight="低", skirt_length="短裙", saturation="高"),
], 25, 15))

# Case 6: Winter 4-piece
tests.append(("Winter 4-piece (0C)", [
    mk(category="JSK", name="Wine JSK", primary_color="红", style_tags=["优雅"],
       temperature_score=6, visual_weight="中", skirt_length="长裙",
       thickness="中", fabric_type="柄图", saturation="中"),
    mk(category="衬衫", name="Cream blouse", primary_color="白", style_tags=["优雅"],
       temperature_score=3, visual_weight="中", sleeve_length="长袖",
       sleeve_style="小姬袖", thickness="薄", fabric_type="纯色", saturation="低"),
    mk(category="外搭", name="Brown cardigan", primary_color="棕",
       style_tags=["优雅"], temperature_score=4, visual_weight="高",
       sleeve_length="长袖", sleeve_style="常规袖", thickness="中",
       fabric_type="纯色", saturation="低"),
    mk(category="外套", name="Camel coat", primary_color="棕", style_tags=["elo"],
       temperature_score=9, sleeve_length="长袖", sleeve_style="常规袖",
       thickness="厚", fabric_type="纯色", saturation="低"),
    mk(category="鞋", name="Brown boots", primary_color="棕",
       temperature_score=3, saturation="低"),
], 0, -6))

# Case 7: OP + outer (spring)
tests.append(("OP + outer (spring 20C)", [
    mk(category="OP", name="Lavender OP", primary_color="紫", style_tags=["甜美"],
       temperature_score=4, visual_weight="中", sleeve_length="短袖",
       sleeve_style="窄型袖", skirt_length="中裙", thickness="薄",
       fabric_type="柄图", saturation="中"),
    mk(category="外搭", name="White bolero", primary_color="白", style_tags=["甜美"],
       temperature_score=2, visual_weight="高", sleeve_length="短袖",
       sleeve_style="窄袖", thickness="薄", fabric_type="纯色", saturation="低"),
    mk(category="鞋", name="Purple shoes", primary_color="紫",
       temperature_score=2, saturation="中"),
], 20, 12))

# Case 8: Chaotic clash
tests.append(("Chaotic clash (spring 18C)", [
    mk(category="JSK", name="Navy JSK", primary_color="蓝", style_tags=["哥特"],
       temperature_score=5, visual_weight="中", skirt_length="长裙",
       thickness="中", fabric_type="纯色", saturation="高"),
    mk(category="衬衫", name="Red blouse", primary_color="红", style_tags=["甜美"],
       temperature_score=3, visual_weight="高", sleeve_length="长袖",
       sleeve_style="大姬袖", thickness="薄", fabric_type="纯色", saturation="高"),
    mk(category="外搭", name="Green outer", primary_color="绿", style_tags=["elo"],
       temperature_score=3, visual_weight="高", sleeve_length="长袖",
       sleeve_style="宽袖", thickness="薄", fabric_type="纯色", saturation="高"),
], 18, 10))


if __name__ == "__main__":
    print("=" * 60)
    for name, items, dt, mt in tests:
        report = score_outfit(items, day_temp=dt, min_temp=mt)
        print(f"[{name}]")
        print(f"  Total: {report.total}/100 [{report.grade}]")
        if report.fatal:
            print(f"  FATAL: {report.fatal_reason}")
            print()
            continue
        a = report.module_a
        b = report.module_b
        c = report.module_c
        d = report.module_d
        print(f"  A(struct): {a.get('score',0)}/35 | B(color): {b.get('score',0)}/30 | C(silhouette): {c.get('score',0)}/25 | D(element): {d.get('score',0)}/10")
        if a.get("a1", {}).get("penalties"):
            for p in a["a1"]["penalties"]:
                print(f"  X {p}")
        if b.get("details"):
            for dtl in b["details"]:
                print(f"  - {dtl}")
        if d.get("details"):
            for dtl in d["details"]:
                print(f"  - {dtl}")
        print()
    print("=" * 60)
