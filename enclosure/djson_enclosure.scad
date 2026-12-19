/*  D JSON — DJ deck enclosure (parametric OpenSCAD source)
    ---------------------------------------------------------
    Parts (set `part` below, or pass -D 'part="lid"' on the command line):
      "base"          tray that holds the half-size breadboard
      "lid"           top panel with joystick, beat dial, NEXT + LOAD, 4 effect buttons
      "button_cap"    print 6
      "dial_knob"     beat-builder knob
      "diffuser"      thin strip behind the NeoPixel windows (print in white)
      "fit_test"      small test piece: print this first to check the pot, a button and the joystick
      "assembly"      exploded preview of everything (not for printing)

    Units are millimetres. Measure your own parts with calipers and update
    the "Measure these" section before printing — every hole and pocket
    is computed from those numbers.
*/

part = "assembly";

/* ---------- Measure these ---------- */
// Half-size breadboard (400 tie points)
bb_l = 84;          // long side
bb_w = 55;          // short side
bb_h = 9.5;         // height
// ESP32 USB port (ESP32 sits on the breadboard, USB end facing the LEFT wall)
usb_above_bb = 4.5; // height of the USB port's centre above the breadboard top
usb_w = 13;         // cutout width  (fits the plug's plastic body)
usb_h = 8;          // cutout height
// 12 x 12 mm tactile switches
sw_body      = 12.0;  // body width
sw_body_h    = 3.6;   // body height, without the plunger
sw_total_h   = 7.3;   // height to the top of the plunger
sw_plunger_d = 6.8;   // plunger diameter
// Joystick module (KY-023 / HW-504): it hangs under the lid on 4 posts
joy_hole_d   = 27;        // round opening the stick moves in
joy_holes    = [27, 20];  // distance between its mounting holes (centre to centre)
joy_drop     = 11;        // lid underside to the TOP of the joystick's circuit board
joy_screw_d  = 2.5;       // for M3 self-tapping screws (2.0 for M2.5)
// Potentiometer (beat dial) — mounts through the lid with its nut
panel_hole_d = 7.5;   // M7 threaded bushing + clearance
shaft_d      = 6.0;
d_flat       = 4.5;   // across-flat size of a D-shaft
pot_shaft    = "round";   // "D" or "round"
// NeoPixel stick (8 LEDs)
np_count = 8;
np_pitch = 6.35;

/* ---------- Box ---------- */
box_l    = 160;   // outer length (X)
box_w    = 100;   // outer depth  (Y)
inner_h  = 38;    // floor to underside of lid
wall     = 2.4;
floor_t  = 2.0;
lid_t    = 2.5;
corner_r = 6;
fit      = 0.3;   // general clearance

/* ---------- Layout on the lid ---------- */
ctrl_y  = 34;                 // the row of controls (distance from front edge)
joy_x   = 38;                 // joystick (crossfader)
dial_x  = 82;                 // beat dial (potentiometer)
buttons = [ [116, 44], [140, 44], [116, 20], [140, 20],     // effects
            [24, 80], [48, 80] ];                          // song picking
labels  = [ "DROP", "ECHO", "STUTTER", "SWEEP", "NEXT", "LOAD" ];
logo_x  = 102;                // centre of the engraved "D JSON"

$fn = 64;

/* ---------- Derived values ---------- */
top_z   = floor_t + inner_h;             // top of the walls = underside of lid
pocket  = [bb_l + 1.2, bb_w + 1.2];       // breadboard pocket (0.6 mm clearance per side)
pocket_xy = [wall, box_w - wall - pocket[1]];   // pushed into the back-left corner
boss_d  = 7.2;
boss_hole = 2.6;                          // for M3 thread-forming / self-tapping screws
bosses  = [ [wall + 3.3, wall + 3.3],
            [box_l - wall - 3.3, wall + 3.3],
            [box_l - wall - 3.3, box_w - wall - 3.3],
            [pocket_xy[0] + pocket[0] + 4.6, box_w - wall - 3.3] ];
np_z    = top_z - 9;                      // centre height of the NeoPixel windows
dif     = [np_count * np_pitch + 6, 14, 1.2];   // diffuser plate
cap_d   = 10.8;  flange_d = 14;  flange_t = 1.5;  cap_rise = 3.5;
ledge_t = 1.0;
flange_zone = (sw_total_h - sw_body_h) - ledge_t + flange_t;  // plunger meets the flange at rest
cradle_in = flange_d + 1;
cradle_out = cradle_in + 3.2;
cradle_h = flange_zone + ledge_t + sw_body_h + 0.4;

/* ---------- Helpers ---------- */
module rbox(l, w, h, r) { linear_extrude(h) offset(r) offset(-r) square([l, w]); }

module shaft_hole(kind, depth) {
    linear_extrude(depth)
        if (kind == "D")
            intersection() {
                circle(d = shaft_d + 0.2);
                translate([-10, -10]) square([10 + d_flat - shaft_d / 2 + 0.1, 20]);
            }
        else circle(d = shaft_d + 0.1);
}

/* ---------- Base ---------- */
module bb_rim() {
    translate([pocket_xy[0] - 1.6, pocket_xy[1] - 1.6, 0])
        difference() {
            cube([pocket[0] + 3.2, pocket[1] + 3.2, floor_t + 3]);
            translate([1.6, 1.6, -1]) cube([pocket[0], pocket[1], 10]);
        }
}

module usb_cut() {
    cy = pocket_xy[1] + pocket[1] / 2;
    cz = floor_t + bb_h + usb_above_bb;
    translate([-1, cy, cz]) rotate([0, 90, 0])
        linear_extrude(wall + 2) offset(2) offset(-2) square([usb_h, usb_w], center = true);
}

module np_cut() {
    // one little window per LED ("pixel windows")
    for (i = [0 : np_count - 1])
        translate([box_l / 2 + (i - (np_count - 1) / 2) * np_pitch - 2.2, -1, np_z - 3.5])
            cube([4.4, wall + 2, 7]);
    // recess on the inside for the diffuser strip
    translate([box_l / 2 - dif[0] / 2 - fit, wall - dif[2], np_z - dif[1] / 2 - fit])
        cube([dif[0] + 2 * fit, dif[2] + 2, dif[1] + 2 * fit]);
}

module base() {
    difference() {
        union() {
            difference() {
                rbox(box_l, box_w, top_z, corner_r);
                translate([wall, wall, floor_t]) rbox(box_l - 2 * wall, box_w - 2 * wall, top_z, corner_r - wall);
            }
            for (b = bosses) translate([b[0], b[1], 0]) cylinder(d = boss_d, h = top_z);
            bb_rim();
        }
        for (b = bosses) translate([b[0], b[1], floor_t]) cylinder(d = boss_hole, h = top_z);
        // clear the rounded inner corner so the breadboard sits flat in its pocket
        translate([pocket_xy[0], pocket_xy[1], floor_t]) cube([pocket[0], pocket[1], bb_h + 2]);
        usb_cut();
        np_cut();
    }
}

/* ---------- Lid (modelled as installed: underside at z = 0) ---------- */
module cradle() {   // holds one 12x12 tactile switch under a button hole (built upward, then flipped)
    difference() {
        translate([-cradle_out / 2, -cradle_out / 2, 0]) cube([cradle_out, cradle_out, cradle_h]);
        translate([-cradle_in / 2, -cradle_in / 2, -1]) cube([cradle_in, cradle_in, flange_zone + 1]);
        cylinder(d = sw_plunger_d + 0.8, h = flange_zone + ledge_t + 1);
        translate([-(sw_body + 0.4) / 2, -(sw_body + 0.4) / 2, flange_zone + ledge_t])
            cube([sw_body + 0.4, sw_body + 0.4, 20]);
    }
}

module skirt() {   // short lip that locates the lid inside the walls
    difference() {
        translate([wall + fit, wall + fit, -2])
            difference() {
                rbox(box_l - 2 * (wall + fit), box_w - 2 * (wall + fit), 2, corner_r - wall - fit);
                translate([1.2, 1.2, -1]) rbox(box_l - 2 * (wall + fit) - 2.4, box_w - 2 * (wall + fit) - 2.4, 4, 1);
            }
        for (b = bosses) translate([b[0], b[1], -5]) cylinder(d = boss_d + 1.2, h = 10);
    }
}

module engravings() {
    e = 0.6;
    // vinyl-record rings around the joystick
    for (r = [16, 20, 24])
        translate([joy_x, ctrl_y, lid_t - e])
            difference() { cylinder(r = r + 0.4, h = 2); cylinder(r = r - 0.4, h = 2); }
    // one dot per drum layer around the beat dial (they grow with each layer)
    angs = [-120, -40, 40, 120];
    for (i = [0 : 3])
        translate([dial_x + 13 * sin(angs[i]), ctrl_y + 13 * cos(angs[i]), lid_t - e])
            cylinder(d = 1.6 + 0.4 * i, h = 2);
    // effect names under each button
    for (i = [0 : len(buttons) - 1])
        translate([buttons[i][0], buttons[i][1] - 9, lid_t - e])
            linear_extrude(2) text(labels[i], size = (len(labels[i]) > 5 ? 2.6 : 3),
                                   font = "Liberation Sans:style=Bold", halign = "center", valign = "center");
    // logo
    translate([logo_x, 76, lid_t - 0.8])
        linear_extrude(2) text("D JSON", size = 11, font = "Liberation Sans:style=Bold",
                               halign = "center", valign = "center");
    translate([logo_x, 64, lid_t - e])
        linear_extrude(2) text("HOUSE REMIX DECK", size = 3.2, font = "Liberation Sans:style=Bold",
                               halign = "center", valign = "center", spacing = 1.3);
}

module lid() {
    difference() {
        union() {
            rbox(box_l, box_w, lid_t, corner_r);
            skirt();
            for (b = buttons) translate([b[0], b[1], 0]) mirror([0, 0, 1]) cradle();
            joystick_posts();
        }
        for (b = bosses) translate([b[0], b[1], -20]) {
            cylinder(d = 3.4, h = 40);
            translate([0, 0, 20 + lid_t - 1.4]) cylinder(d = 6.4, h = 5);   // counterbore for the screw head
        }
        translate([joy_x, ctrl_y, -5]) cylinder(d = joy_hole_d, h = lid_t + 10);
        translate([dial_x, ctrl_y, -5]) cylinder(d = panel_hole_d, h = lid_t + 10);
        for (sx = [-1, 1], sy = [-1, 1])
            translate([joy_x + sx * joy_holes[0] / 2, ctrl_y + sy * joy_holes[1] / 2, -joy_drop - 1])
                cylinder(d = joy_screw_d, h = joy_drop);
        for (b = buttons) translate([b[0], b[1], -5]) cylinder(d = cap_d + 2 * fit, h = lid_t + 10);
        engravings();
    }
}

module joystick_posts() {   // 4 posts the joystick board screws onto, from underneath
    for (sx = [-1, 1], sy = [-1, 1])
        translate([joy_x + sx * joy_holes[0] / 2, ctrl_y + sy * joy_holes[1] / 2, -joy_drop])
            cylinder(d = 6, h = joy_drop + 0.01);
}

/* ---------- Small parts ---------- */
module button_cap() {   // flange down for printing
    cylinder(d = flange_d, h = flange_t);
    translate([0, 0, flange_t]) {
        cylinder(d = cap_d, h = lid_t + cap_rise - 0.8);
        translate([0, 0, lid_t + cap_rise - 0.8]) cylinder(d1 = cap_d, d2 = cap_d - 1.6, h = 0.8);
    }
}

module dial_knob() {   // beat-dial knob with a pointer line
    h = 14;
    difference() {
        cylinder(d1 = 18, d2 = 16.5, h = h);
        translate([0, 0, -1]) shaft_hole(pot_shaft, 12);
        translate([-0.7, 1.5, h - 0.8]) cube([1.4, 7, 2]);
    }
}

module diffuser() { cube(dif); }

module fit_test() {   // quick print: a pot hole, one button hole with its cradle, and the joystick mount
    translate([0, 0, lid_t]) rotate([180, 0, 0])
    difference() {
        union() {
            translate([0, -17, 0]) cube([92, 34, lid_t]);
            translate([31, 0, 0]) mirror([0, 0, 1]) cradle();
            for (sx = [-1, 1], sy = [-1, 1])
                translate([68 + sx * joy_holes[0] / 2, sy * joy_holes[1] / 2, -joy_drop])
                    cylinder(d = 6, h = joy_drop + 0.01);
        }
        translate([11, 0, -5]) cylinder(d = panel_hole_d, h = lid_t + 10);
        translate([31, 0, -5]) cylinder(d = cap_d + 2 * fit, h = lid_t + 10);
        translate([68, 0, -5]) cylinder(d = joy_hole_d, h = lid_t + 10);
        for (sx = [-1, 1], sy = [-1, 1])
            translate([68 + sx * joy_holes[0] / 2, sy * joy_holes[1] / 2, -joy_drop - 1])
                cylinder(d = joy_screw_d, h = joy_drop);
    }
}

/* ---------- Output ---------- */
module lid_print() { translate([0, 0, lid_t]) rotate([180, 0, 0]) lid(); }

module assembly() {
    color("#2A2540") base();
    color("#3A3352") translate([0, 0, top_z + 18]) lid();
    for (b = buttons) color("#FF4FA8") translate([b[0], b[1], top_z + 18 - flange_t]) button_cap();
    // joystick stand-in
    color("#1B1B1F") translate([joy_x, ctrl_y, top_z + 18 - joy_drop]) {
        translate([-17, -13, -1.6]) cube([34, 26, 1.6]);
        cylinder(d = 16, h = joy_drop + lid_t + 4);
        translate([0, 0, joy_drop + lid_t + 4]) cylinder(d = 20, h = 6);
    }
    color("#FF4FA8") translate([dial_x, ctrl_y, top_z + 18 + lid_t + 8]) dial_knob();
    color("white") translate([box_l / 2 - dif[0] / 2, wall - dif[2], np_z - dif[1] / 2]) diffuser();
    // breadboard stand-in, for checking the fit
    color("#E8E4DA") translate([pocket_xy[0] + 0.6, pocket_xy[1] + 0.6, floor_t]) cube([bb_l, bb_w, bb_h]);
}

if      (part == "base")         base();
else if (part == "lid")          lid_print();
else if (part == "button_cap")   button_cap();
else if (part == "dial_knob")    dial_knob();
else if (part == "diffuser")     diffuser();
else if (part == "fit_test")     fit_test();
else                             assembly();
