include <../overhead_radar_case.scad>
style = "instrument";
which = "bezel";
module W() {
    if (style == "instrument") instrument_world() children();
    else translate([0, 0, -z_cut]) rotate([a_lean, 0, 0]) children();
}
module pi_dummy() {
    translate([0, 0, -depth + standoff_h]) {
        translate([-32.5, -28, 0]) cube([85, 56, 1.6]);
        translate([-10, -20, 1.6]) cube([40, 40, 9]);
    }
}
port_x = style == "instrument" ? 34 : 32;
port_y = style == "instrument" ? -(S / 2 - 22) : -(R - 44);
if (which == "bezel") W() { if (style == "instrument") instrument_bezel(); else puck_bezel(); }
if (which == "body") W() { if (style == "instrument") instrument_box(); else puck_body(); }
if (which == "ring") W() { if (style == "instrument") translate([0, 0, -ring_t]) retaining_ring(); else puck_retaining_ring(); }
if (which == "screen") W() translate([0, 0, pad_t]) cylinder(d = disp_d, h = disp_t - 0.3);
if (which == "glass") W() translate([0, 0, pad_t + disp_t - 0.3]) cylinder(d = view_d, h = 0.3);
if (which == "pi") W() pi_dummy();
if (which == "grommet") W() translate([port_x, port_y, -box_h - 1.6]) antenna_grommet();
if (which == "stand" && style == "instrument") stand_with_slot();

// ---------- extra parts for the assembly guide ----------
power_y = port_y;
module button_screw(len, d, head_d, head_h) {   // head on top at z=0, shaft pointing down (-z)
    cylinder(d = head_d, h = head_h, $fn = 24);
    translate([0, 0, -len]) cylinder(d = d, h = len, $fn = 16);
}
// foam band stuck on the ring, against the back edge of the screen
if (which == "foam") W() difference() {
    cylinder(d = disp_d - 2 * ring_lip + 12, h = pad_t);
    translate([0, 0, -1]) cylinder(d = disp_d - 2 * ring_lip, h = pad_t + 2);
}
// 4 x M2.5 x 8 through the ring into the bezel (heads on the ring's back face)
if (which == "screws_ring") W() for (a = [45:90:359]) rotate(a) translate([ring_screw_r, 0, -ring_t])
    mirror([0, 0, 1]) button_screw(8, 2.5, 4.6, 1.5);
// 4 x M2.5 x 6 holding the Pi on its standoffs
if (which == "screws_pi") W() for (x = [-1, 1], y = [-1, 1])
    translate([x * pi_holes[0] / 2, y * pi_holes[1] / 2, -depth + standoff_h + 1.6]) button_screw(6, 2.5, 4.6, 1.5);
// M3 button heads: 4 in the instrument's corners, 3 around the puck
if (which == "screws_case") W() {
    if (style == "instrument") for (x = [-1, 1], y = [-1, 1]) translate([x * corner_c, y * corner_c, bezel_h - screw_head_depth]) button_screw(16, 3, 5.7, 1.65);
    else for (a = [0, 120, 240]) rotate(a + 90) translate([R - 3, 0, bezel_h - screw_head_depth]) button_screw(16, 3, 5.7, 1.65);
}
// RTL-SDR dongle lying on the floor beside the Pi's USB ports
if (which == "dongle") W() translate([60, -36, -depth]) { cube([12, 72, 12]); translate([3, 72, 4]) cube([6, 8, 4]); }
// power lead: plug inside, cable out through the 16 mm hole
if (which == "cable_power") W() translate([0, power_y, -box_h]) {
    translate([-4, -6, wall]) cube([8, 12, 14]);
    translate([0, 0, -45]) cylinder(d = 4, h = 45 + wall, $fn = 16);
}
// antenna lead out through the grommet
if (which == "cable_antenna") W() translate([port_x, port_y, -box_h]) {
    translate([0, 0, wall]) cylinder(d = 8, h = 10, $fn = 6);
    translate([0, 0, -60]) cylinder(d = 3, h = 60 + wall, $fn = 12);
}
