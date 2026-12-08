import copy
import unittest

import aggregator as a
import dashboard as d
import lab_page as lp
from test_aggregator import FakePmx
from test_dashboard import REJECTED
from test_printer_page import GOLD, INK, fonts, px


def served():
    """The Lab page's object the aggregator serves from the reconstructed replies, on its second poll (with rates)."""
    get, cache = FakePmx(), {}
    a.lab_page(get, cache, 1000.0)
    get.count(None, 20000)
    return a.lab_page(get, cache, 1010.0)


def screen(lab, title):
    return next(s for s in lab.screens if s[0] == title)


class ParseTest(unittest.TestCase):
    def test_without_data_the_page_says_what_is_wrong_and_what_to_do(self):
        for state, words in (("no token", "proxmenux-token.sh"), ("denied", "refused"), ("offline", "no answer")):
            lab = lp.parse({"state": state})
            self.assertEqual(len(lab.screens), 1)
            self.assertIn(words, " ".join(row[1] for row in lab.screens[0][2]))

    def test_the_overview_comes_first_with_cpu_memory_and_temperature(self):
        title, big, rows = lp.parse(served()).screens[0]
        self.assertEqual(title, "PROXMOX")
        self.assertEqual(big, (("CPU", "7%", 0.074), ("MEMORY", "41%", 0.413), ("CPU TEMP", "46°", 0.46)))
        values = {row[1]: (row[2], row[3]) for row in rows}
        self.assertEqual(values["health"], ("Storage: nas-backup unavailable", "warn"))
        self.assertEqual(values["guests"][0], "2 of 3 running")
        self.assertEqual(values["network"][0], "↓2.0kB/s ↑1.0kB/s")

    def test_the_network_is_a_tree_of_bridges_and_their_guests(self):
        _, _, rows = screen(lp.parse(served()), "NETWORK")
        self.assertEqual(rows[0], (0, "vmbr0 · enp3s0 1G", "↓2.0kB/s ↑1.0kB/s", "ok", None))
        self.assertEqual(rows[1][:4], (1, "├ CT 100 adguard", "↓2.0kB/s ↑1.0kB/s", ""))
        self.assertEqual(rows[2][:4], (1, "└ VM 101 homeassistant", "↓2.0kB/s ↑1.0kB/s", ""))
        self.assertEqual(rows[2][4], 1.0)  # the busiest guest fills its bar

    def test_storage_sensors_and_alerts_get_their_own_screens(self):
        lab = lp.parse(served())
        titles = ["PROXMOX", "NETWORK", "GUESTS", "STORAGE", "SENSORS", "ALERTS", "ALERTS"]  # 10 checks and more
        self.assertEqual([s[0] for s in lab.screens], titles)
        storage = {row[1]: row for row in screen(lab, "STORAGE")[2]}
        self.assertEqual(storage["nvme0n1 Samsung SSD 980 PRO 1TB"][2:4], ("41°  3% worn  passed", "ok"))
        self.assertEqual(storage["rpool"][2:], ("ONLINE  22% full", "ok", 0.22))
        self.assertEqual(storage["nas-backup nfs"][3], "crit")
        sensors = {row[1]: row for row in screen(lab, "SENSORS")[2]}
        self.assertEqual(sensors["CPU Package"][2:], ("46° (high 80°)", "ok", 0.46))
        self.assertEqual(sensors["UPS ups"][2:4], ("OL  100%  42 min  load 12%", "ok"))
        alerts = [row[1:4] for row in screen(lab, "ALERTS")[2]]
        self.assertIn(("storage", "nas-backup unavailable", "warn"), alerts)
        self.assertIn(("Storage nas-backup (nfs) is not available", "12-07 22:01", "warn"), alerts)
        self.assertIn(("qmstart 105: start failed: QEMU exited with code 1", "12-07 18:22", "crit"), alerts)

    def test_sections_without_data_say_so_and_an_unknown_disk_is_not_a_problem(self):
        _, _, rows = lp.parse({"state": "ok"}).screens[0]
        values = {row[1]: row[2] for row in rows}
        self.assertEqual((values["health"], values["alerts"], values["disks"]), ("no data", "no data", "no data"))
        disks = [{"name": "sda", "health": "healthy"}, {"name": "sdb", "health": "unknown"}]
        _, _, rows = lp.parse({"state": "ok", "disks": disks}).screens[0]
        self.assertEqual(next(row[2:4] for row in rows if row[1] == "disks"), ("1 healthy, 1 unknown", "info"))

    def test_a_task_that_only_warned_is_a_warning_not_a_failure(self):
        tasks = [
            {"type": "vzstart", "vmid": "217", "status": "WARNINGS: 1", "end": "12-08 14:08"},
            {"type": "qmstart", "vmid": "105", "status": "start failed", "end": "12-07 18:22"},
        ]
        rows = screen(lp.parse({"state": "ok", "tasks": tasks}), "ALERTS")[2]
        self.assertEqual([row[3] for row in rows if row[1].startswith(("vzstart", "qmstart"))], ["warn", "crit"])

    def test_a_long_section_takes_as_many_screens_as_it_needs(self):
        page = served()
        page["guests"] = [dict(page["guests"][0], id=k) for k in range(lp.ROWS * 2 + 1)]
        titles = [s[0] for s in lp.parse(page).screens]
        self.assertEqual(titles.count("GUESTS"), 3)

    def test_broken_shapes_are_rejected_and_odd_values_shown_as_unknown(self):
        for bad in ([], "x", {"state": "ok", "guests": [1]}, {"state": "ok", "net": [{"guests": ["x"]}]}):
            with self.assertRaises(REJECTED, msg=bad):
                d.normalise({"pages": [{"title": "Lab", "proxmox": bad}]})
        lab = lp.parse({"state": "ok", "cpu": "hot", "temp": None, "guests": [{"id": "x", "name": 7}]})
        self.assertEqual(lab.screens[0][1][0], ("CPU", "?", None))
        self.assertEqual(screen(lab, "GUESTS")[2][0][1], "VM ? 7")


class PageTest(unittest.TestCase):
    def setUp(self):
        self.screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        self.page = lp.LabPage(self.screen, *fonts())
        self.served = served()

    def test_first_draw_paints_everything_then_only_rows_that_change(self):
        lab = lp.parse(self.served)
        self.assertEqual(self.page.draw(lab, 0), [(0, d.H)])
        self.assertEqual(self.page.draw(lab, 1), [])
        self.assertEqual(px(self.screen, 8, 4), GOLD)  # the badge
        busier = copy.deepcopy(self.served)
        busier["load"] = [9.0, 9.0, 9.0]
        ((y0, y1),) = self.page.draw(lp.parse(busier), 2)
        self.assertEqual(y1 - y0, lp.ROW_H)

    def test_scrolling_moves_a_screen_at_a_time_within_the_first_and_the_last(self):
        lab = lp.parse(self.served)
        self.page.draw(lab, 0)
        for step, top in ((-1, 0), (1, 1), (1, 2), (1, 3), (1, 4), (1, 5), (1, 6), (1, 6)):  # 7 screens
            self.page.scroll(lab, step)
            self.assertEqual(self.page.top, top)
        self.assertEqual(self.page.draw(lab, 1), [(0, d.H)])  # another screen: all of it

    def test_a_short_label_leaves_its_room_to_the_value(self):
        lab = lp.Lab("ok", "pve", (("T", None, ((0, "x", "v" * 40, "", None),)),))
        self.page.draw(lab, 0)
        self.assertEqual(px(self.screen, 160, lp.HEAD_H + 4 + 5), INK)  # the value reaches left of the middle

    def test_without_data_the_badge_is_ink(self):
        self.page.draw(lp.parse({"state": "offline"}), 0)
        self.assertEqual(px(self.screen, 8, 4), INK)

    def test_the_dashboard_scrolls_the_lab_page_with_vertical_swipes(self):
        big, small, tiny = fonts()
        view = lp.LabPage(self.screen, big, small, tiny)
        dash = d.Dashboard(self.screen, big, lab=view)
        dash.set_data(d.normalise({"pages": [{"title": "Lab", "proxmox": self.served}]}), 0)
        self.assertEqual(dash.draw(0), [(0, d.H)])
        dash.press((200, 250), (200, 100), 1)
        dash.draw(1)
        self.assertEqual(view.top, 1)


if __name__ == "__main__":
    unittest.main()
