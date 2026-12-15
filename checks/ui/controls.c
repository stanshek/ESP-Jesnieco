#include <stdio.h>
#include <assert.h>
#include <time.h>
#include <stdint.h>
static uint32_t fake_ms;
static int simulated_clock(clockid_t id, struct timespec *out) {
    (void)id;
    out->tv_sec = fake_ms / 1000;
    out->tv_nsec = (long)(fake_ms % 1000) * 1000000;
    return 0;
}
#define clock_gettime simulated_clock
#include "app_hello.c"
#undef clock_gettime
static struct app_hello sample;
static unsigned images;
static uint16_t active_image;
static const uint16_t *borrowed;
static esp_gsp_canvas_release_cb_t release_canvas;
static void *release_context;
static bool reject_frame;

static void finish_canvas(void)
{
    if (release_canvas) release_canvas(release_context);
    release_canvas = NULL;
    release_context = NULL;
    borrowed = NULL;
}

esp_gsp_err_t esp_gsp_canvas_push(esp_gsp_handle_t ui, uint16_t bind, const void *pixels, size_t stride,
                                  esp_gsp_canvas_release_cb_t callback, void *context)
{
    (void)ui;
    assert(bind == GSP_HELLO_BIND_VIEWFINDER && stride == 480 && pixels && callback);
    if (reject_frame) return ESP_GSP_ERR_NO_MEM;
    finish_canvas();
    borrowed = pixels;
    release_canvas = callback;
    release_context = context;
    return ESP_GSP_OK;
}

esp_gsp_err_t esp_gsp_canvas_stop(esp_gsp_handle_t ui, uint16_t bind)
{
    (void)ui;
    assert(bind == GSP_HELLO_BIND_VIEWFINDER && borrowed);
    finish_canvas();
    return ESP_GSP_OK;
}

esp_gsp_err_t esp_gsp_set_image_ex(esp_gsp_handle_t ui, uint16_t bind, const void *data, size_t size,
                                   const esp_gsp_image_options_t *options)
{
    assert(data && size > 16 && !memcmp(data,"qoif",4));
    static const uint8_t home_size[] = {0, 0, 420 >> 8, 420 & 255, 0, 0, 360 >> 8, 360 & 255};
    assert(!memcmp((const uint8_t *)data + 4, home_size, sizeof(home_size)));
    assert(options->ownership == ESP_GSP_IMAGE_BORROW && options->cache_key);
    active_image = bind;
    ++images;
    options->on_release(options->release_ctx);
    options->on_complete(ui,bind,GSP_OK,options->complete_ctx);
    return ESP_GSP_OK;
}

static struct {
    bool visible, track, alert, marker;
    int normal, hot, marker_x;
    char name[80], reset[80], value[80], status[80];
} limits[5];

esp_gsp_err_t esp_gsp_component_set_position(esp_gsp_handle_t ui, gsp_component_key_t key,
                                             int32_t x, int32_t y)
{
    (void)ui;
    static const gsp_component_key_t markers[] = {
        GSP_HELLO_OBJ_KEY_QUOTA_MARK_0, GSP_HELLO_OBJ_KEY_QUOTA_MARK_1,
        GSP_HELLO_OBJ_KEY_QUOTA_MARK_2, GSP_HELLO_OBJ_KEY_QUOTA_MARK_3,
        GSP_HELLO_OBJ_KEY_QUOTA_MARK_4
    };
    for (unsigned i = 0; i < 5; ++i) {
        if (key != markers[i]) continue;
        assert(x >= 2 && x <= 202 && y == 2);
        limits[i].marker_x = x;
        return ESP_GSP_OK;
    }
    assert(key == GSP_HELLO_OBJ_KEY_PET && x >= 7 && x <= 53 && y == 55);
    return ESP_GSP_OK;
}
/* Native GSP bridge contracts; no secrets or physical button values are logged. */
static bool home, keyboard, permit, further, fail_row;
static bool usage_data, unread_dot, card_visible, fail_detail, fail_switch;
static char card_title[128], center_title[4][128], center_status[4][96], quota_wait[96];
static bool center_rows[4];
static unsigned switches, rejected_switches;
static gsp_component_key_t visible_key = GSP_HELLO_OBJ_KEY_HERMES;
static gsp_component_key_t panel_key(unsigned panel)
{
    static const gsp_component_key_t keys[] = {
        [PANEL_HOME] = GSP_HELLO_OBJ_KEY_HERMES,
        [PANEL_USAGE] = GSP_HELLO_OBJ_KEY_USAGE,
        [PANEL_QUOTA] = GSP_HELLO_OBJ_KEY_QUOTA,
        [PANEL_TEAM] = GSP_HELLO_OBJ_KEY_TEAM,
    };
    assert(panel < sizeof(keys) / sizeof(*keys));
    return keys[panel];
}

static bool on_panel(unsigned panel)
{
    return sample.panel == panel && sample.visible_panel == panel && visible_key == panel_key(panel);
}

esp_gsp_err_t esp_gsp_component_set_many(esp_gsp_handle_t ui, const gsp_component_update_t *items,
                                         size_t count)
{
    (void)ui;
    assert(count == 2 && items[0].key == visible_key && items[1].key != visible_key);
    assert(items[0].key == panel_key(sample.visible_panel) && items[1].key == panel_key(sample.panel));
    for (size_t i = 0; i < count; ++i)
        assert(items[i].prop == GSP_COMPONENT_PROP_VISIBLE && items[i].value.type == GSP_VALUE_BOOL);
    assert(!items[0].value.data.boolean && items[1].value.data.boolean);
    if (fail_switch) {
        ++rejected_switches;
        return ESP_GSP_ERR_NO_MEM;
    }
    visible_key = items[1].key;
    ++switches;
    return ESP_GSP_OK;
}
static char total[32], weekly[32], note[48], tool[32], waiting[64], day[8];
static int peak, today;
esp_gsp_err_t esp_gsp_component_set_value(esp_gsp_handle_t ui, gsp_component_key_t key, int32_t n)
{
    (void)ui;
    assert(n >= 0 && n <= 100);
    if (key == GSP_HELLO_OBJ_KEY_DAY_BAR_0) peak = n;
    if (key == GSP_HELLO_OBJ_KEY_DAY_BAR_6) today = n;
#define CAPTURE(i) \
    if (key == GSP_HELLO_OBJ_KEY_QUOTA_BAR_##i) limits[i].normal = n; \
    if (key == GSP_HELLO_OBJ_KEY_QUOTA_HOT_##i) limits[i].hot = n
    CAPTURE(0); CAPTURE(1); CAPTURE(2); CAPTURE(3); CAPTURE(4);
#undef CAPTURE
    return ESP_GSP_OK;
}
static char heading[80];
static unsigned dots;
esp_gsp_err_t esp_gsp_component_set_visible(esp_gsp_handle_t ui, gsp_component_key_t key, bool visible)
{
    (void)ui;
    static const gsp_component_key_t ids[] = {
        GSP_HELLO_OBJ_KEY_DOT_0, GSP_HELLO_OBJ_KEY_DOT_1, GSP_HELLO_OBJ_KEY_DOT_2,
        GSP_HELLO_OBJ_KEY_DOT_3, GSP_HELLO_OBJ_KEY_DOT_4, GSP_HELLO_OBJ_KEY_DOT_5,
    };
    for (unsigned i = 0; i < PIN_DIGITS; ++i) {
        if (key == ids[i]) {
            dots = visible ? dots | (1u << i) : dots & ~(1u << i);
        }
    }
    if (key == GSP_HELLO_OBJ_KEY_HOME) home = visible;
    assert(key != GSP_HELLO_OBJ_KEY_USAGE && key != GSP_HELLO_OBJ_KEY_HERMES &&
           key != GSP_HELLO_OBJ_KEY_TEAM && key != GSP_HELLO_OBJ_KEY_QUOTA);
    if (key == GSP_HELLO_OBJ_KEY_TEAM_UNREAD) unread_dot = visible;
    if (key == GSP_HELLO_OBJ_KEY_TEAM_CARD) card_visible = visible;
#define ROW(i) if (key == GSP_HELLO_OBJ_KEY_TEAM_ROW_##i) center_rows[i] = visible
    ROW(0); ROW(1); ROW(2); ROW(3);
#undef ROW
#define QUOTA(i) \
    if (key == GSP_HELLO_OBJ_KEY_QUOTA_ROW_##i) limits[i].visible = visible; \
    if (key == GSP_HELLO_OBJ_KEY_QUOTA_TRACK_##i) limits[i].track = visible; \
    if (key == GSP_HELLO_OBJ_KEY_QUOTA_ALERT_##i) limits[i].alert = visible; \
    if (key == GSP_HELLO_OBJ_KEY_QUOTA_MARK_##i) limits[i].marker = visible
    QUOTA(0); QUOTA(1); QUOTA(2); QUOTA(3); QUOTA(4);
#undef QUOTA
    if (key == GSP_HELLO_OBJ_KEY_USAGE_DATA) usage_data = visible;
    if (key == GSP_HELLO_OBJ_KEY_KEYS) keyboard = visible;
    if (key == GSP_HELLO_OBJ_KEY_PERMIT) permit = visible;
    if (key == GSP_HELLO_OBJ_KEY_FURTHER) further = visible;
    return ESP_GSP_OK;
}

esp_gsp_err_t esp_gsp_component_set_text(esp_gsp_handle_t ui, gsp_component_key_t key, const char *text)
{
    (void)ui;
    if (key == GSP_HELLO_OBJ_KEY_PIN_TITLE) {
        snprintf(heading, sizeof(heading), "%s", text);
    }
    if (key == GSP_HELLO_OBJ_KEY_ROW_0 && fail_row) return ESP_GSP_ERR_INVALID_STATE;
    if (key == GSP_HELLO_OBJ_KEY_USAGE_TOTAL) snprintf(total,sizeof total,"%s",text);
    if (key == GSP_HELLO_OBJ_KEY_USAGE_WEEK) snprintf(weekly,sizeof weekly,"%s",text);
    if (key == GSP_HELLO_OBJ_KEY_USAGE_NOTE) snprintf(note,sizeof note,"%s",text);
    if (key == GSP_HELLO_OBJ_KEY_USAGE_WAIT) snprintf(waiting,sizeof waiting,"%s",text);
    if (key == GSP_HELLO_OBJ_KEY_TOOL_NAME_0) snprintf(tool,sizeof tool,"%s",text);
    if (key == GSP_HELLO_OBJ_KEY_DAY_NAME_0) snprintf(day,sizeof day,"%s",text);
    if (key == GSP_HELLO_OBJ_KEY_TEAM_LINE_0 && fail_detail) return ESP_GSP_ERR_NO_MEM;
#define CAPTURE(k,dest) if (key == GSP_HELLO_OBJ_KEY_##k) snprintf(dest,sizeof(dest),"%s",text)
    CAPTURE(TEAM_LINE_0,card_title);
    CAPTURE(QUOTA_WAIT,quota_wait);
#define ROW(i) CAPTURE(TEAM_TITLE_##i,center_title[i]); CAPTURE(TEAM_STATUS_##i,center_status[i])
    ROW(0); ROW(1); ROW(2); ROW(3);
#undef ROW
#define QUOTA(i) \
    CAPTURE(QUOTA_NAME_##i,limits[i].name); CAPTURE(QUOTA_RESET_##i,limits[i].reset); \
    CAPTURE(QUOTA_VALUE_##i,limits[i].value); CAPTURE(QUOTA_STATUS_##i,limits[i].status)
    QUOTA(0); QUOTA(1); QUOTA(2); QUOTA(3); QUOTA(4);
#undef QUOTA
#undef CAPTURE
    return ESP_GSP_OK;
}

static void press(gsp_hello_action_t action)
{
    const esp_gsp_event_t event = {.type = ESP_GSP_EVENT_CALL, .scene_id = 0, .action_id = action};
    touch(NULL, &event, &sample);
}

static void wait_ticks(unsigned count)
{
    while (count--) { fake_ms += TICK_MS; tick(NULL, &sample); }
}

static void present(const char *state, const char *text)
{
    app_hello_status(&sample, state, text);
    wait_ticks(1);
}

static void enter_pattern(unsigned seed)
{
    for (unsigned i = 0; i < PIN_DIGITS; ++i) {
        press((gsp_hello_action_t)(GSP_HELLO_ACTION_DIGIT_0 + (i + seed) % 10));
    }
}

static unsigned pulses;
static void count_feedback(void)
{
    assert(pthread_mutex_trylock(&sample.lock) == 0);
    pthread_mutex_unlock(&sample.lock);
    ++pulses;
}

static void test_pin(void)
{
    char pin[7];
    char empty[7] = {0};
    app_hello_set_pin_feedback(&sample, count_feedback);
    present("pin_set", NULL);
    assert(keyboard && !home);
    press(GSP_HELLO_ACTION_ERASE_PIN);
    press(GSP_HELLO_ACTION_CLEAR_PIN);
    press(GSP_HELLO_ACTION_NEXT);
    assert(!pulses);
    press(GSP_HELLO_ACTION_DIGIT_8);
    press(GSP_HELLO_ACTION_DIGIT_2);
    assert(dots == 3 && pulses == 2);
    press(GSP_HELLO_ACTION_ERASE_PIN);
    assert(dots == 1 && !sample.digits[1] && pulses == 3);
    press(GSP_HELLO_ACTION_CLEAR_PIN);
    assert(!dots && !memcmp(sample.digits, empty, sizeof empty) && pulses == 4);
    pulses = 0;
    enter_pattern(0);
    assert(sample.pin.mode == REPEAT && !app_hello_take_pin(&sample,pin));
    wait_ticks(ENTRY_TIMEOUT_TICKS);
    assert(pulses == PIN_DIGITS);
    assert(sample.pin.mode == CREATE && !memcmp(sample.first,empty,sizeof empty));
    enter_pattern(0);
    enter_pattern(1);
    assert(pulses == 3 * PIN_DIGITS);
    assert(sample.pin.mode == MISMATCH && !memcmp(sample.first,empty,sizeof empty));
    assert(!app_hello_take_pin(&sample,pin) && !dots);
    enter_pattern(0);
    enter_pattern(0);
    assert(!keyboard && !home && sample.pin.mode == BUSY);
    assert(pulses == 5 * PIN_DIGITS);
    pulses = 0;
    press(GSP_HELLO_ACTION_DIGIT_0);
    press(GSP_HELLO_ACTION_ERASE_PIN);
    press(GSP_HELLO_ACTION_CLEAR_PIN);
    assert(!memcmp(sample.first,empty,sizeof empty));
    assert(app_hello_take_pin(&sample,pin));
    for (int i=0;i<PIN_DIGITS;++i) assert(pin[i] == '0'+i);
    assert(!pin[PIN_DIGITS] && !memcmp(sample.digits,empty,sizeof empty));
    wipe(pin,sizeof pin);
    assert(!app_hello_take_pin(&sample,pin));
    present("pin_wait","38");
    assert(!keyboard && !strcmp(heading,"38 秒后再试"));
    enter_pattern(1);
    assert(!app_hello_take_pin(&sample,pin));
    present("pin_blocked","请稍候");
    assert(!keyboard && !home);
    press(GSP_HELLO_ACTION_DIGIT_0);
    assert(!pulses);
    present("pin_error",NULL);
    assert(keyboard && !home);
    present("reply","不可见");
    assert(!home && !sample.current.view && !sample.pending.view);
    enter_pattern(2);
    assert(pulses == PIN_DIGITS);
    assert(app_hello_take_pin(&sample,pin));
    wipe(pin,sizeof pin);
    app_hello_unlock(&sample);
    present("ready",NULL);
    assert(home && !keyboard);
    press(GSP_HELLO_ACTION_DIGIT_1);
    present("speak","正在朗读");
    press(GSP_HELLO_ACTION_LOCK_NOW);
    assert(!home && !keyboard && !sample.current.text[0] && !sample.rows[0][0]);
    assert(app_hello_take_lock(&sample) && !app_hello_take_lock(&sample));
    present("pin",NULL);
    assert(keyboard && !home);
    assert(pulses == PIN_DIGITS);
    press(GSP_HELLO_ACTION_DIGIT_1);
    wait_ticks(ENTRY_TIMEOUT_TICKS);
    assert(pulses == PIN_DIGITS + 1);
    assert(!dots && !memcmp(sample.digits,empty,sizeof empty));
    app_hello_set_pin_feedback(&sample, NULL);
    press(GSP_HELLO_ACTION_DIGIT_0);
    assert(dots == 1 && pulses == PIN_DIGITS + 1);
    app_hello_unlock(&sample);
    puts("PASS PIN feedback on accepted edits only, retries, sixth digit, disabled feedback");
}

static void test_review(void)
{
    char text[1026];
    memset(text,'a',sizeof text);
    text[1024]=0;
    present("approve",text);
    assert(sample.pages == 10 && !permit);
    press(GSP_HELLO_ACTION_NEXT);
    assert(sample.page == 0);
    for (unsigned i=0;i<9;i++) {
        wait_ticks(ACCEPT_TICKS);
        press(GSP_HELLO_ACTION_ALLOW);
        assert(!app_hello_take_approval(&sample) && !permit);
        press(GSP_HELLO_ACTION_NEXT);
    }
    assert(sample.page == 9 && !permit);
    wait_ticks(ACCEPT_TICKS);
    assert(permit);
    press(GSP_HELLO_ACTION_PREVIOUS);
    assert(!permit && sample.page == 8);
    wait_ticks(ACCEPT_TICKS);
    press(GSP_HELLO_ACTION_NEXT);
    wait_ticks(ACCEPT_TICKS);
    press(GSP_HELLO_ACTION_ALLOW);
    assert(!permit && app_hello_take_approval(&sample)==1);
    press(GSP_HELLO_ACTION_ALLOW);
    assert(!app_hello_take_approval(&sample));
    present("more",text);
    assert(!further);
    press(GSP_HELLO_ACTION_MORE);
    assert(!app_hello_take_more(&sample));
    for (unsigned i=0;i<9;i++) press(GSP_HELLO_ACTION_NEXT);
    assert(further);
    press(GSP_HELLO_ACTION_MORE);
    assert(!further && app_hello_take_more(&sample) && !app_hello_take_more(&sample));
    text[1024]='x';
    text[1025]=0;
    const char *bad[] = {text,"","  ","a\xef","操作🙂","文件\u202e字符","执行\t命令"};
    for (unsigned i=0;i<sizeof(bad)/sizeof(bad[0]);i++) {
        present("approve",bad[i]);
        assert(!sample.valid);
        wait_ticks(ACCEPT_TICKS);
        assert(!permit);
        press(GSP_HELLO_ACTION_ALLOW);
        assert(!app_hello_take_approval(&sample));
        press(GSP_HELLO_ACTION_DENY);
        assert(app_hello_take_approval(&sample)==-1 && !app_hello_take_approval(&sample));
    }
    fail_row = true;
    present("approve","操作");
    wait_ticks(ACCEPT_TICKS);
    assert(!permit);
    fail_row = false;
    present("approve","写入文件");
    wait_ticks(ACCEPT_TICKS);
    assert(permit);
    app_hello_status(&sample,"approve","新请求");
    press(GSP_HELLO_ACTION_ALLOW);
    assert(!app_hello_take_approval(&sample));
    wait_ticks(ACCEPT_TICKS);
    press(GSP_HELLO_ACTION_ALLOW);
    press(GSP_HELLO_ACTION_LOCK_NOW);
    assert(!app_hello_take_approval(&sample) && !home);
}

static void test_pet(void)
{
    unsigned baseline=images;
    present("pin",NULL);
    pet_pointer(NULL,210,150,true,&sample);
    pet_pointer(NULL,210,150,false,&sample);
    wait_ticks(50);
    assert(!sample.pet.enabled && images==baseline);
    app_hello_unlock(&sample);
    present("ready",NULL);
    assert(active_image==GSP_HELLO_BIND_PET && sample.pet.mode==0);
    pet_pointer(NULL,220,130,true,&sample);
    pet_pointer(NULL,220,130,false,&sample);
    assert(pet_pose(&sample.pet,pet_now()).row==3);
    present("record",NULL);
    assert(sample.pet.mode==6);
    pet_pointer(NULL,220,130,true,&sample);
    pet_pointer(NULL,120,130,false,&sample);
    assert(pet_pose(&sample.pet,pet_now()).row==6);
    present("think",NULL);
    assert(sample.pet.mode==7);
    present("speak","测试");
    assert(active_image==GSP_HELLO_BIND_PET_REPLY && sample.pet.mode==3);
    present("reply","一句话");
    assert(sample.pet.mode==8);
    present("reply","一\n二\n三\n四");
    assert(active_image==GSP_HELLO_BIND_PET_BADGE);
    present("error","检查网络");
    assert(sample.pet.mode==5);
    present("approve","操作");
    assert(!sample.pet.enabled);
    press(GSP_HELLO_ACTION_LOCK_NOW);
    assert(!home && !sample.pet.enabled);
    app_hello_take_lock(&sample);
}

static void swipe(int x, int y, int dx, int dy)
{
    pet_pointer(NULL,x,y,true,&sample);
    pet_pointer(NULL,x+dx,y+dy,true,&sample);
    pet_pointer(NULL,0,0,false,&sample);
    wait_ticks(1);
}

static void test_panel_priority(void)
{
    unsigned before = switches;
    pet_pointer(NULL,240,160,true,&sample);
    wait_ticks(5);
    assert(!sample.pet.row && !sample.pet_dx);
    pet_pointer(NULL,251,161,true,&sample); /* First clear direction wins, even after reversal. */
    pet_pointer(NULL,160,162,true,&sample);
    pet_pointer(NULL,240,160,true,&sample);
    wait_ticks(40); /* Passing the hold deadline cannot turn a swipe into a jump. */
    assert(!sample.pet.row && !sample.pet_dx && on_panel(PANEL_HOME));
    pet_pointer(NULL,160,160,false,&sample);
    assert(on_panel(PANEL_TEAM) && switches == before + 1);
    swipe(240,160,4,1);
    assert(on_panel(PANEL_QUOTA) && switches == before + 2);
    swipe(240,160,4,1);
    assert(on_panel(PANEL_USAGE) && switches == before + 3);
    swipe(180,160,106,0);
    assert(on_panel(PANEL_HOME) && switches == before + 4);
    swipe(300,160,-106,0);
    assert(on_panel(PANEL_USAGE) && switches == before + 5);
    swipe(300,160,-6,0);
    assert(on_panel(PANEL_QUOTA) && switches == before + 6);
    swipe(300,160,-6,0);
    assert(on_panel(PANEL_TEAM) && switches == before + 7);
    swipe(300,160,-5,0);
    assert(on_panel(PANEL_HOME) && switches == before + 8);

    /* The second press could be a double tap. Do not jump on contact. */
    swipe(240,160,1,1);
    assert(on_panel(PANEL_HOME) && sample.pet.row == 3);
    pet_pointer(NULL,240,160,true,&sample);
    assert(sample.pet.row == 3);
    pet_pointer(NULL,235,162,false,&sample); /* Release-only flick. */
    assert(on_panel(PANEL_USAGE));
    swipe(230,175,7,0);
    assert(on_panel(PANEL_HOME) && !sample.pet.tap);
    swipe(240,160,1,22);
    assert(on_panel(PANEL_HOME) && sample.pet.row == 4);
    wait_ticks(50);
    pet_pointer(NULL,240,160,true,&sample);
    pet_pointer(NULL,250,160,true,&sample);
    present("record",NULL);
    pet_pointer(NULL,250,160,false,&sample);
    assert(on_panel(PANEL_HOME) && sample.pet.mode == 6);
    present("ready",NULL);
    assert(!sample.pet.row && switches == before + 10);
    puts("PASS four-panel loops in both directions, reversals, held swipe, tap, vertical stroke and preemption");
}

static void test_reply_switches(void)
{
    const app_usage_t value = {.active=2,.expected=2};
    const char *answer = "第一行\n二\n三\n四\n五\n六\n七\n第八行";
    present("reply","今天是星期一。");
    swipe(345,200,-5,0);
    assert(on_panel(PANEL_USAGE) && !sample.pet.enabled);
    uint32_t id = app_hello_take_usage(&sample);
    assert(id);
    app_hello_usage_result(&sample,id,APP_HELLO_LOADED,&value);
    wait_ticks(1);
    assert(usage_data && on_panel(PANEL_USAGE));
    swipe(110,250,214,4);
    assert(on_panel(PANEL_HOME) && !usage_data && sample.pet_bind == GSP_HELLO_BIND_PET_REPLY);
    assert(!strcmp(sample.rows[0],"今天是星期一。"));
    present("more",answer);
    press(GSP_HELLO_ACTION_NEXT);
    assert(sample.page == 1 && further);
    swipe(350,416,-200,0);
    assert(on_panel(PANEL_HOME) && !app_hello_take_more(&sample));
    unsigned baseline = switches;
    for (int i=0; i<100; ++i) {
        int dx = i%2 ? -140 : 150;
        id = 0;
        static const panel_t panels[] = {PANEL_USAGE, PANEL_QUOTA, PANEL_TEAM};
        for (int step=0; step<3; ++step) {
            swipe(240,200,dx,1);
            panel_t expected = panels[dx > 0 ? 2-step : step];
            assert(on_panel(expected) && !sample.pet.enabled);
            press(GSP_HELLO_ACTION_PREVIOUS);
            press(GSP_HELLO_ACTION_MORE);
            assert(sample.page == 1 && !app_hello_take_more(&sample));
            if (expected == PANEL_USAGE) {
                id = app_hello_take_usage(&sample);
                assert(id);
                if (i%2) app_hello_usage_result(&sample,id,APP_HELLO_LOADED,&value);
            } else {
                assert(!app_hello_take_usage(&sample) && !usage_data && !sample.usage_dirty);
            }
        }
        swipe(240,200,dx,2);
        app_hello_usage_result(&sample,id,APP_HELLO_LOADED,&value);
        wait_ticks(1);
        assert(on_panel(PANEL_HOME) && !usage_data && !sample.usage_dirty && further);
        assert(sample.page == 1 && !strcmp(sample.rows[0],"第八行"));
        assert(sample.pet_bind==GSP_HELLO_BIND_PET_BADGE);
    }
    assert(switches == baseline + 400);
    press(GSP_HELLO_ACTION_MORE);
    swipe(335,210,-190,2);
    assert(on_panel(PANEL_HOME) && app_hello_take_more(&sample) && !app_hello_take_more(&sample));

    present("reply",answer);
    press(GSP_HELLO_ACTION_NEXT);
    fail_switch = true;
    swipe(320,205,-216,2);
    assert(sample.panel == PANEL_USAGE && sample.visible_panel == PANEL_HOME &&
           visible_key == GSP_HELLO_OBJ_KEY_HERMES);
    fail_switch = false;
    wait_ticks(1);
    assert(on_panel(PANEL_USAGE));
    id = app_hello_take_usage(&sample);
    assert(id);
    app_hello_status(&sample,"ready",NULL);  /* reply expires mid-request */
    app_hello_usage_result(&sample,id,APP_HELLO_LOADED,&value);
    wait_ticks(1);
    assert(on_panel(PANEL_USAGE) && usage_data && !sample.ticket && !sample.pet.enabled);
    assert(!sample.page && !sample.rows[0][0] && !sample.current.text[0]);
    swipe(110,200,230,4);
    assert(on_panel(PANEL_HOME) && is_view(&sample,"ready") && sample.pet_bind==GSP_HELLO_BIND_PET);
    puts("PASS answer and more, 100 four-panel loops, atomic retry, late usage and 45s expiry");
}

static void test_usage(void)
{
    uint8_t wire[APP_USAGE_BYTES] = {'T','O','K','2',3,0,11,28};
    app_usage_t data;
    wire[8+4] = 2;  /* A 64-bit counter above UINT32_MAX. */
    wire[56+4] = wire[64+4] = 1;
    memcpy(wire+88,"Codex",5);
    assert(!app_usage_decode(wire,sizeof wire - 1,&data));
    wire[65] = 1;
    assert(!app_usage_decode(wire,sizeof wire,&data) && !data.days[0]);
    wire[65] = 0;
    wire[95] = 'X';
    assert(!app_usage_decode(wire,sizeof wire,&data));
    wire[95] = 0;
    wire[5] = 7;
    assert(!app_usage_decode(wire,sizeof wire,&data));
    wire[5] = 0;
    assert(!app_usage_decode(wire,sizeof wire,&data));
    wire[124] = 1;
    wire[125] = 2;
    assert(app_usage_decode(wire,sizeof wire,&data) && data.counts[0]==(1ULL<<32));
    assert(data.active == 1 && data.expected == 2);
    present("pin",NULL);
    swipe(320,160,-220,1);
    assert(on_panel(PANEL_HOME) && !app_hello_take_usage(&sample));
    app_hello_unlock(&sample);
    present("ready",NULL);
    test_panel_priority();
    swipe(300,160,-130,160);
    swipe(370,41,-210,0);
    assert(on_panel(PANEL_HOME) && !app_hello_take_usage(&sample) && sample.pet.enabled);
    pet_pointer(NULL,350,160,true,&sample);
    pet_pointer(NULL,140,168,false,&sample);
    assert(home && on_panel(PANEL_USAGE) && !sample.pet.enabled);
    uint32_t id = app_hello_take_usage(&sample);
    assert(id && !app_hello_take_usage(&sample));
    app_hello_usage_result(&sample,id,APP_HELLO_LOADING,NULL);
    wait_ticks(2);
    assert(!usage_data && !app_hello_take_usage(&sample));
    wait_ticks(USAGE_POLL_MS / TICK_MS);
    id = app_hello_take_usage(&sample);
    assert(id);
    app_hello_usage_result(&sample,id,APP_HELLO_LOADED,&data);
    data.days[6] = 0;
    wait_ticks(2);
    assert(usage_data && !strcmp(total,"4.29B") && !strcmp(weekly,"12.9B"));
    assert(!strcmp(note,"同步延迟 · 缺数据") && !strcmp(tool,"Codex"));
    assert(peak==100 && today==50 && !strcmp(day,"二"));
    swipe(160,150,160,12);
    assert(on_panel(PANEL_HOME) && !usage_data && !strcmp(total," ") && !strcmp(tool," ") && !peak);
    swipe(350,160,-210,0);
    id = app_hello_take_usage(&sample);
    swipe(110,160,200,0);
    swipe(350,160,-210,0);
    uint32_t next = app_hello_take_usage(&sample);
    assert(next && next != id);
    app_hello_usage_result(&sample,id,APP_HELLO_EXPIRED,NULL);
    app_hello_usage_result(&sample,next,APP_HELLO_UNAVAILABLE,NULL);
    wait_ticks(2);
    assert(on_panel(PANEL_USAGE) && !usage_data && !strcmp(waiting,"暂时无法获取用量"));
    wait_ticks(USAGE_RETRY_MS/TICK_MS);
    id = app_hello_take_usage(&sample);
    assert(id);
    memset(&data,0,sizeof data);
    data.active = data.expected = 2;
    app_hello_usage_result(&sample,id,APP_HELLO_LOADED,&data);
    wait_ticks(2);
    assert(usage_data && !strcmp(total,"0") && !today);
    wait_ticks(USAGE_REFRESH_MS/TICK_MS);
    id = app_hello_take_usage(&sample);
    assert(id);
    present("record",NULL);
    app_hello_usage_result(&sample,id,APP_HELLO_LOADED,&data);
    assert(on_panel(PANEL_HOME) && !usage_data && sample.pet.mode==6);
    test_reply_switches();
    const char *blocked[]={"record","think","speak","approve","wifi","error"};
    for(unsigned i=0;i<sizeof(blocked)/sizeof(blocked[0]);++i) {
        present(blocked[i],"测试");
        swipe(310,150,-200,0);
        swipe(130,150,200,0);
        assert(on_panel(PANEL_HOME) && !app_hello_take_usage(&sample) && !app_hello_take_approval(&sample));
    }
    present("ready",NULL);
    swipe(360,175,-224,5);
    id = app_hello_take_usage(&sample);
    press(GSP_HELLO_ACTION_LOCK_NOW);
    app_hello_usage_result(&sample,id,APP_HELLO_LOADED,&data);
    wait_ticks(2);
    assert(on_panel(PANEL_HOME) && !home && !usage_data && app_hello_take_lock(&sample));
    app_hello_unlock(&sample);
    present("ready",NULL);
    swipe(360,175,-224,5);
    id = app_hello_take_usage(&sample);
    app_hello_usage_result(&sample,id,APP_HELLO_EXPIRED,NULL);
    wait_ticks(2);
    assert(!home && on_panel(PANEL_HOME) && app_hello_take_lock(&sample));
    puts("PASS TOK2 validation, swipe priority, dashboard data, errors, polling, delayed replies and lock");
}

static bool unlit(app_hello_lights_t frame)
{
    const app_hello_lights_t black = {0};
    return !memcmp(&frame, &black, sizeof(frame));
}

static void feed_board(app_hello_environment_t input, unsigned samples)
{
    app_hello_lights_t lights;
    while (samples--) {
        app_hello_environment(&sample, &input, &lights);
        wait_ticks(2);
    }
}

static void test_interaction(void)
{
    app_hello_environment_t input = {.present = true, .light = 75};
    app_hello_lights_t frame;
    present("pin", NULL);
    input.motion = input.upper = true;
    feed_board(input, 100);
    assert(!home && keyboard && !dots && unlit(sample.lights));
    assert(!app_hello_take_approval(&sample) && !app_hello_take_more(&sample));
    app_hello_unlock(&sample);
    present("ready", NULL);
    feed_board(input, 4);  /* No rising edge from a pad held across PIN. */
    assert(!sample.pet.row && !unlit(sample.lights));
    input.motion = input.upper = false;
    feed_board(input, 2);
    input.upper = true;
    feed_board(input, 1);
    wait_ticks(10); /* The same sample must never debounce itself. */
    assert(!sample.pet.row);
    feed_board(input, 1);
    assert(sample.heart_visible && sample.pet.row == 3 && sample.lights.rgb[4][0] > 0 &&
           !sample.lights.rgb[5][0]);
    feed_board(input, 30);
    assert(sample.pet.row == 0 && !sample.heart_visible);
    input.upper = false;
    input.lower = true;
    feed_board(input, 2);
    assert(sample.pet.row == 4 && sample.lights.rgb[5][1] && !sample.lights.rgb[4][1]);
    input.lower = false;
    input.light = 0;
    feed_board(input, 26);
    assert(!sample.shade_visible);
    input.light = 50;
    feed_board(input, 5);
    input.light = 11;
    feed_board(input, 41);
    assert(sample.shade_visible && !sample.nap_visible);
    input.light = 18; /* Within hysteresis band. */
    feed_board(input, 270);
    assert(sample.nap_visible && sample.shade_visible && unlit(sample.lights));
    unsigned before = images;
    feed_board(input, 50);
    assert(before == images);
    input.motion = true;
    feed_board(input, 2);
    assert(!sample.nap_visible && sample.shade_visible && sample.pet.row == 1);
    feed_board(input, 27);
    assert(sample.pet.row == 3);
    feed_board(input, 350);
    assert(!sample.nap_visible && sample.ambient.effect == NO_REACTION);
    input.motion = false;
    feed_board(input, 310);
    assert(sample.nap_visible);
    swipe(240,160,1,1);
    wait_ticks(1);
    assert(!sample.nap_visible && sample.pet.row == 3);
    feed_board(input, 310);
    assert(sample.nap_visible);
    input.light = 80;
    feed_board(input, 41);
    assert(!sample.nap_visible && !sample.shade_visible && sample.pet.row == 1);
    feed_board(input, 3005);
    assert(sample.nap_visible && unlit(sample.lights));
    swipe(240,160,5,1);
    feed_board(input, 2);
    assert(on_panel(PANEL_TEAM) && !sample.pet.enabled && !sample.nap_visible);
    input.lower = true;
    feed_board(input, 4);
    swipe(240,160,-5,1);
    feed_board(input, 3);
    assert(on_panel(PANEL_HOME) && !sample.pet.row);
    input.lower = false;
    input.light = 0;
    feed_board(input, 310);
    assert(sample.nap_visible);
    present("record", NULL);
    feed_board(input, 2);
    assert(!sample.nap_visible && !sample.shade_visible && sample.pet.mode == 6);
    present("think", NULL);
    feed_board(input, 2);
    assert(sample.lights.rgb[0][2] > sample.lights.rgb[0][1]);
    present("speak","测试");
    feed_board(input, 2);
    assert(!unlit(sample.lights));
    present("reply","测试");
    feed_board(input, 3);
    assert(sample.lights.rgb[0][1] > sample.lights.rgb[0][0]);
    feed_board(input, 70);
    assert(unlit(sample.lights));
    present("error","测试");
    feed_board(input, 2);
    assert(sample.lights.rgb[0][0] > sample.lights.rgb[0][1]);
    present("approve","测试");
    input.upper = input.motion = input.lower = true;
    feed_board(input, 60);
    assert(permit && !app_hello_take_approval(&sample) && !app_hello_take_more(&sample));
    assert(!sample.nap_visible && sample.lights.rgb[0][0] > sample.lights.rgb[0][1]);
    press(GSP_HELLO_ACTION_LOCK_NOW);
    app_hello_environment(&sample, &input, &frame);
    assert(unlit(frame) && !home && app_hello_take_lock(&sample));
    app_hello_unlock(&sample);
    present("ready",NULL);
    input.upper = input.motion = input.lower = false;
    fake_ms = UINT32_MAX - 5000u;
    feed_board(input, 310);
    assert(sample.nap_visible);
    wait_ticks(52); /* The sampler has stopped. Return to standalone use. */
    assert(!sample.nap_visible && !sample.shade_visible && unlit(sample.lights));
    wait_ticks(6050);
    assert(!sample.nap_visible && sample.pet.enabled);
    puts("PASS optional board, pad edges, motion, dark/bright, idle, light states, lock, stale and wrap");
}

static void team_tap(int x, int y)
{
    pet_pointer(NULL,x,y,true,&sample);
    pet_pointer(NULL,x,y,false,&sample);
    wait_ticks(2);
}

static void test_team_batch(void)
{
    team_state_t s;
    const uint32_t start = UINT32_MAX - 45000u; /* The 90 s window crosses a clock wrap. */
    app_team_t data = {.event=1, .rows={
        [1]={.flags=APP_TEAM_PRESENT,.state=APP_TEAM_WAITING,.kind=APP_TEAM_KIND_CODE,.waiting=1,.waiting_event=10}}};
    team_reset(&s,start);
    team_update(&s,APP_HELLO_LOADED,&data,false,start);
    assert(team_tick(&s,true,start) && !strcmp(s.message,"待回应 1"));
    assert(team_tick(&s,true,start+6499) && !team_tick(&s,true,start+6500));
    team_read(&s);

    /* A new snapshot with the same pending task is silent. A replacement
     * with the same count is a new unread event, still subject to batching. */
    data.event++;
    data.rows[1].age++;
    team_update(&s,APP_HELLO_LOADED,&data,false,start+10000);
    assert(!s.unread && !team_tick(&s,true,start+10000));
    data.event++;
    data.rows[1].waiting_event++;
    team_update(&s,APP_HELLO_LOADED,&data,false,start+30000);
    assert(s.unread && s.queued && !team_tick(&s,true,start+30000));
    data.event++;
    data.rows[2] = (app_team_row_t){.flags=APP_TEAM_PRESENT,.state=APP_TEAM_FAILED,.kind=APP_TEAM_KIND_JOB,.failed=1};
    team_update(&s,APP_HELLO_LOADED,&data,false,start+60000);
    assert(!team_tick(&s,true,start+89999));
    assert(team_tick(&s,true,start+90000) && !s.queued && s.alert == APP_TEAM_WAITING);
    assert(!strcmp(s.message,"待回应 1 · 中断/失败 1"));
    assert(!team_tick(&s,true,start+96500) && !team_tick(&s,true,start+180000));
    puts("PASS collaboration replacement IDs, 90 s notification merge and clock wrap");
}

static void test_team_reconnect(void)
{
    team_state_t s;
    app_team_t data = {.event=1, .rows={
        [3]={.flags=APP_TEAM_PRESENT,.state=APP_TEAM_WAITING,.kind=APP_TEAM_KIND_CODE,.waiting=2,.waiting_event=17,
             .local_ready=1,.remote_total=2,.remote_online=2}}};
    const app_team_row_t complete = data.rows[3];
    team_reset(&s,0);
    team_update(&s,APP_HELLO_LOADED,&data,true,0); /* Seen on the open panel. */
    assert(!s.unread);
    data.event++;
    data.rows[3].remote_online = 1;
    data.rows[3].waiting = 1;
    data.rows[3].waiting_event = 18;
    team_update(&s,APP_HELLO_LOADED,&data,false,30000);
    assert(!s.unread && !team_tick(&s,true,30000));
    data.event++;
    data.rows[3] = complete;
    team_update(&s,APP_HELLO_LOADED,&data,false,60000);
    assert(!s.unread && !team_tick(&s,true,60000));

    /* Neither a disconnected source nor a whole-service outage should
     * cause the old pending set to be announced upon recovery. */
    data.rows[3] = (app_team_row_t){.flags=APP_TEAM_PRESENT,.state=APP_TEAM_UNAVAILABLE,.remote_total=2};
    data.event = 0;
    team_update(&s,APP_HELLO_LOADED,&data,false,90000);
    assert(!s.unread && !team_tick(&s,true,90000));
    data.rows[3] = complete;
    data.event = 3;
    team_update(&s,APP_HELLO_LOADED,&data,false,120000);
    assert(!s.unread && !team_tick(&s,true,120000));
    team_update(&s,APP_HELLO_UNAVAILABLE,NULL,false,150000);
    assert(!s.data.event && !s.unread);
    team_update(&s,APP_HELLO_LOADED,&data,false,180000);
    assert(!s.unread && !team_tick(&s,true,180000));
    data.event++;
    data.rows[3].waiting_event++;
    team_update(&s,APP_HELLO_LOADED,&data,false,210000);
    assert(s.unread && team_tick(&s,true,210000) && !strcmp(s.message,"待回应 2"));
    puts("PASS T3 partial and full reconnect, service recovery and new waiting task");
}

static void test_team_sleep(void)
{
    team_state_t s;
    app_team_t data = {.event=1, .rows={
        [0]={.flags=APP_TEAM_PRESENT,.state=APP_TEAM_RUNNING,.kind=APP_TEAM_KIND_AUTOMATION,.running=2,.done=3}}};
    team_reset(&s,0);
    team_update(&s,APP_HELLO_LOADED,&data,false,1000);
    assert(!team_tick(&s,false,1000) && s.queued && !s.showing);
    data.event++;
    data.rows[1] = (app_team_row_t){.flags=APP_TEAM_PRESENT,.state=APP_TEAM_WAITING,.waiting=1,.waiting_event=11};
    data.rows[2] = (app_team_row_t){.flags=APP_TEAM_PRESENT,.state=APP_TEAM_FAILED,.failed=1};
    team_update(&s,APP_HELLO_LOADED,&data,false,31000);
    assert(!team_tick(&s,false,31000) && !s.showing);
    data.event++;
    data.rows[3] = (app_team_row_t){.flags=APP_TEAM_PRESENT,.state=APP_TEAM_WAITING,.waiting=2,.waiting_event=12,
                                    .local_ready=1,.remote_total=2,.remote_online=1};
    team_update(&s,APP_HELLO_LOADED,&data,false,61000);
    assert(!team_tick(&s,false,121000) && s.queued && !s.showing);
    assert(team_tick(&s,true,122000) && !s.queued && s.alert == APP_TEAM_WAITING);
    assert(!strcmp(s.message,"待回应 3 · 中断/失败 1")); /* Two highest priorities, latest totals. */
    assert(!team_tick(&s,true,128500) && !team_tick(&s,false,150000));
    assert(!team_tick(&s,true,250000) && s.unread);
    team_read(&s);
    assert(!s.unread && !team_tick(&s,true,260000));
    puts("PASS collaboration sleep aggregation, priority order and one banner on wake");
}

static void test_panel_tickets(void)
{
    app_team_t data = {.event=1,.rows={
        [0]={.flags=APP_TEAM_PRESENT,.state=APP_TEAM_WAITING,.kind=APP_TEAM_KIND_CODE,.waiting=1,.waiting_event=4}},
        .item_count=1,.items={{.source=0,.id=4,.type=APP_ITEM_WAITING,.title="Build"}}};
    present("pin",NULL);
    app_hello_unlock(&sample);
    present("ready",NULL);
    wait_ticks(55);
    uint32_t background = app_hello_take_team(&sample);
    assert(background);
    swipe(340,180,-140,0);
    uint32_t old = app_hello_take_usage(&sample);
    assert(on_panel(PANEL_USAGE) && old && old != background);
    app_hello_team_result(&sample,background,APP_HELLO_LOADED,&data);
    wait_ticks(2);
    assert(sample.team.unread && !sample.team_banner && sample.ticket == old);

    swipe(340,180,-140,0);
    assert(on_panel(PANEL_QUOTA) && sample.team.unread && !sample.ticket);
    unsigned before = switches, rejected = rejected_switches;
    fail_switch = true;
    swipe(340,180,-140,0);
    assert(rejected_switches > rejected && switches == before);
    assert(sample.panel == PANEL_TEAM && sample.visible_panel == PANEL_QUOTA &&
           visible_key == GSP_HELLO_OBJ_KEY_QUOTA && sample.team.unread);
    team_tap(240,163); /* A rejected transition cannot open a hidden task. */
    assert(!sample.team.cursor.detail.id && !sample.ticket && switches == before && sample.team.unread);
    fail_switch = false;
    wait_ticks(2);
    assert(on_panel(PANEL_TEAM) && switches == before + 1 && !sample.team.unread && center_rows[0]);
    assert(!app_hello_take_usage(&sample));
    wait_ticks(1501);
    uint32_t foreground = app_hello_take_team(&sample);
    assert(foreground && foreground != background);
    fail_switch = true;
    swipe(150,180,140,0);
    assert(sample.panel == PANEL_QUOTA && sample.visible_panel == PANEL_TEAM &&
           visible_key == GSP_HELLO_OBJ_KEY_TEAM && switches == before + 1);
    fail_switch = false;
    wait_ticks(2);
    assert(on_panel(PANEL_QUOTA) && switches == before + 2 && !center_rows[0]);
    swipe(150,180,140,0);
    assert(on_panel(PANEL_USAGE) && !app_hello_team_ack(&sample,foreground));
    uint32_t fresh = app_hello_take_usage(&sample);
    assert(fresh && fresh != old && fresh != foreground);
    app_hello_usage_result(&sample,old,APP_HELLO_EXPIRED,NULL);
    assert(!app_hello_take_lock(&sample) && sample.ticket == fresh);
    data.event++;
    data.rows[0].waiting_event++;
    data.items[0].id++;
    app_hello_team_result(&sample,foreground,APP_HELLO_LOADED,&data);
    wait_ticks(2);
    assert(sample.team.unread && !sample.team_banner && sample.ticket == fresh);
    swipe(160,180,140,0);
    assert(on_panel(PANEL_HOME) && !sample.ticket && sample.team_unread && unread_dot);
    swipe(160,180,140,0);
    assert(on_panel(PANEL_TEAM) && !sample.team.unread && !sample.team_unread && !unread_dot);
    team_tap(240,163);
    assert(card_visible && sample.team.cursor.detail.id == data.items[0].id);
    swipe(160,180,140,0);
    assert(on_panel(PANEL_QUOTA) && !card_visible && !sample.team.cursor.detail.id);
    swipe(160,180,140,0);
    assert(on_panel(PANEL_USAGE));
    swipe(160,180,140,0);
    present("more","继续阅读");
    wait_ticks(1501);
    assert(!app_hello_take_team(&sample)); /* Background polls pause during a reply. */
    swipe(160,180,140,0);
    assert(on_panel(PANEL_TEAM) && !card_visible);
    uint32_t during_reply = app_hello_take_team(&sample);
    assert(during_reply && !app_hello_take_team(&sample));
    app_hello_team_result(&sample,during_reply,APP_HELLO_LOADED,&data);
    wait_ticks(1);
    team_tap(240,163);
    assert(card_visible && !app_hello_take_approval(&sample) && !app_hello_take_more(&sample));
    swipe(340,180,-140,0);
    assert(on_panel(PANEL_HOME) && further && !strcmp(sample.rows[0],"继续阅读"));
    swipe(160,180,140,0);
    assert(on_panel(PANEL_TEAM) && !card_visible);
    present("ready",NULL); /* The reply expired while the panel remained open. */
    assert(on_panel(PANEL_TEAM) && !card_visible && !app_hello_take_approval(&sample));
    swipe(340,180,-140,0);
    assert(on_panel(PANEL_HOME) && !card_visible && !further && !sample.rows[0][0]);
    puts("PASS panel retries, background and foreground tickets, unread dot and reply isolation");
}

static void test_team(void)
{
    app_hello_environment_t board = {.present=true, .light=80};
    app_team_t data = {.hour=11,.minute=23,.event=1,
        .rows={[0]={.flags=APP_TEAM_PRESENT,.state=APP_TEAM_RUNNING,.kind=APP_TEAM_KIND_CODE,.running=2},
               [3]={.flags=APP_TEAM_PRESENT,.state=APP_TEAM_IDLE,.local_ready=1,.remote_total=2,.remote_online=1}}};
    present("pin", NULL);
    assert(!app_hello_take_team(&sample) && !app_hello_team_ack(&sample,0));
    app_hello_unlock(&sample);
    present("ready",NULL);
    wait_ticks(55);
    uint32_t first = app_hello_take_team(&sample);
    assert(first && !app_hello_take_team(&sample));
    app_hello_team_result(&sample,first,APP_HELLO_LOADED,&data);
    feed_board(board,2);
    assert(sample.team_banner && sample.team_unread && unread_dot && sample.team.unread && sample.lights.rgb[0][2]);
    assert(!app_hello_team_ack(&sample,first) && !app_hello_take_approval(&sample));
    wait_ticks(330);
    assert(!sample.team_banner && unread_dot);
    team_tap(232,45); /* The former header shortcut no longer handles taps. */
    assert(on_panel(PANEL_HOME) && sample.team.unread && unread_dot);
    swipe(130,180,160,0);
    assert(on_panel(PANEL_TEAM) && !sample.team.unread && !unread_dot && !app_hello_take_usage(&sample));
    /* Sparse sources keep their identities after removing uninstalled apps. */
    team_tap(378,99);
    assert(center_rows[0] && center_rows[1] && !center_rows[2] && !center_rows[3]);
    assert(!strcmp(center_title[0],"Codex") && !strcmp(center_title[1],"T3 Code"));
    team_tap(240,361);
    assert(!sample.team.cursor.source && !card_visible);
    team_tap(240,229);
    assert(sample.team.cursor.source == 4 && !app_hello_take_approval(&sample));
    team_tap(75,99);
    assert(!sample.team.cursor.source);
    swipe(360,390,-180,0);
    assert(on_panel(PANEL_HOME) && !card_visible && !center_rows[0]);
    wait_ticks(1501);
    uint32_t again = app_hello_take_team(&sample);
    assert(again && again != first);
    data.minute++;
    app_hello_team_result(&sample,again,APP_HELLO_LOADED,&data);
    wait_ticks(2);
    assert(!sample.team_banner && !sample.team.unread);
    data.event++;
    data.rows[0] = (app_team_row_t){.flags=APP_TEAM_PRESENT,.state=APP_TEAM_FAILED,.kind=APP_TEAM_KIND_CODE,.failed=1};
    team_update(&sample.team,APP_HELLO_LOADED,&data,false,fake_ms);
    feed_board(board,3);
    assert(sample.team_banner && sample.lights.rgb[0][0] && !sample.lights.rgb[0][2]);
    data.event++;
    data.rows[0] = (app_team_row_t){.flags=APP_TEAM_PRESENT,.state=APP_TEAM_WAITING,.kind=APP_TEAM_KIND_CODE,.waiting=1};
    team_update(&sample.team,APP_HELLO_LOADED,&data,false,fake_ms);
    feed_board(board,3);
    assert(sample.lights.rgb[0][0] && sample.lights.rgb[0][1] && !app_hello_take_approval(&sample));
    data.event++;
    data.rows[0] = (app_team_row_t){.flags=APP_TEAM_PRESENT,.state=APP_TEAM_DONE,.kind=APP_TEAM_KIND_CODE,.done=1};
    team_update(&sample.team,APP_HELLO_LOADED,&data,false,fake_ms);
    feed_board(board,3);
    assert(!sample.lights.rgb[0][0] && sample.lights.rgb[0][1] && !app_hello_take_approval(&sample));
    swipe(130,180,160,0);
    assert(on_panel(PANEL_TEAM));
    wait_ticks(1600);
    uint32_t pending = app_hello_take_team(&sample);
    assert(pending && !app_hello_team_ack(&sample,pending));
    press(GSP_HELLO_ACTION_LOCK_NOW);
    wait_ticks(2);
    assert(!home && !sample.team.data.event && !app_hello_team_ack(&sample,pending) && unlit(sample.lights));
    assert(app_hello_take_lock(&sample));
    app_hello_unlock(&sample);
    present("ready",NULL);
    wait_ticks(55);
    uint32_t old = app_hello_take_team(&sample);
    assert(old);
    press(GSP_HELLO_ACTION_LOCK_NOW);
    assert(app_hello_take_lock(&sample));
    app_hello_unlock(&sample);
    present("ready",NULL);
    wait_ticks(55);
    uint32_t fresh = app_hello_take_team(&sample);
    assert(fresh && fresh != old);
    app_hello_team_result(&sample,old,APP_HELLO_LOADED,&data);
    app_hello_team_result(&sample,old,APP_HELLO_EXPIRED,NULL);
    assert(!app_hello_take_lock(&sample) && !sample.team.data.event);
    app_hello_team_result(&sample,fresh,APP_HELLO_EXPIRED,NULL);
    wait_ticks(2);
    assert(!home && app_hello_take_lock(&sample));
    puts("PASS collaboration polling, event dedup, LED colors, taps, swipe, session isolation and lock");
}

/* Exercise the same callback path as the HTTPS worker. Never use real tasks. */
static uint32_t center_poll(uint64_t expected)
{
    wait_ticks(31000 / TICK_MS);
    uint32_t ticket = app_hello_take_team(&sample);
    assert(ticket && !app_hello_take_team(&sample));
    assert(!app_hello_team_ack(&sample, ticket + 1));
    assert(app_hello_team_ack(&sample, ticket) == expected);
    assert(app_hello_team_ack(&sample, ticket) == expected); /* stable for this request */
    return ticket;
}

static void center_receive(app_team_t *data, uint64_t ack)
{
    uint32_t ticket = center_poll(ack);
    app_hello_team_result(&sample, ticket, APP_HELLO_LOADED, data);
    wait_ticks(2);
}

static void test_center_items(void)
{
    const uint64_t fresh = UINT64_C(0x76543210abcde123);
    app_team_t data = {.hour=12, .minute=10, .event=15, .item_count=5, .rows={
        [0]={.flags=APP_TEAM_PRESENT,.state=APP_TEAM_WAITING,.kind=APP_TEAM_KIND_CODE,
             .waiting=2,.approval=1,.waiting_event=15,.done=1},
        [1]={.flags=APP_TEAM_PRESENT|APP_TEAM_PROCESS|APP_TEAM_OPEN},
        [2]={.flags=APP_TEAM_PRESENT,.state=APP_TEAM_DONE,.kind=APP_TEAM_KIND_JOB,.fresh=1},
        [3]={.flags=APP_TEAM_PRESENT,.state=APP_TEAM_FAILED,.kind=APP_TEAM_KIND_CODE,
             .failed=1,.interrupted=1,.local_ready=1,.remote_online=1,.remote_total=2},
        [4]={.flags=APP_TEAM_PRESENT|APP_TEAM_PROCESS},
        [5]={.flags=APP_TEAM_PRESENT}},
        .items={
            {.id=10,.source=0,.type=APP_ITEM_APPROVAL,.title="Build"},
            {.id=11,.source=0,.type=APP_ITEM_WAITING,.title="Input"},
            {.id=12,.source=3,.type=APP_ITEM_INTERRUPTED,.title="Review"},
            {.id=13,.source=0,.type=APP_ITEM_UNREAD,.title="Result"},
            {.id=fresh,.source=2,.type=APP_ITEM_FRESH,.title="Report"}
        }
    };
    present("pin",NULL);
    app_hello_unlock(&sample);
    present("ready",NULL);
    swipe(150,180,150,0);
    assert(on_panel(PANEL_TEAM));
    center_receive(&data,0);
    assert(center_rows[0] && center_rows[1] && center_rows[2] && !center_rows[3]);
    assert(strstr(center_status[0],"授权") && strstr(center_status[1],"输入") &&
           strstr(center_status[2],"中断"));
    team_tap(240,163);
    assert(card_visible && sample.team.cursor.detail.id == 10 && strstr(card_title,"Build"));
    press(GSP_HELLO_ACTION_ALLOW);
    press(GSP_HELLO_ACTION_DENY);
    assert(!app_hello_take_approval(&sample) && !app_hello_take_more(&sample));
    team_tap(75,99);
    team_tap(378,99);
    assert(!card_visible && sample.team.cursor.tab == TEAM_ASSISTANTS);
    assert(!strcmp(center_title[1],"Grok Bot"));
    swipe(230,350,4,-150);
    assert(on_panel(PANEL_TEAM) && !strcmp(center_title[0],"Gemini") &&
           !strcmp(center_title[1],"Muse") && !center_rows[2]);
    swipe(230,200,-4,150);
    assert(on_panel(PANEL_TEAM) && !strcmp(center_title[0],"Codex"));
    team_tap(240,99);
    assert(sample.team.cursor.tab == TEAM_INBOX && !center_rows[2]);
    assert(strstr(center_status[0],"未读") && strstr(center_status[1],"新完成"));
    /* A new snapshot between press and release may have reordered the rows. */
    uint32_t refresh = center_poll(0);
    pet_pointer(NULL,240,229,true,&sample);
    ++data.minute;
    app_hello_team_result(&sample,refresh,APP_HELLO_LOADED,&data);
    wait_ticks(2);
    pet_pointer(NULL,240,229,false,&sample);
    wait_ticks(2);
    assert(!card_visible && !sample.team.cursor.detail.id);
    team_tap(240,163);
    assert(card_visible && sample.team.cursor.detail.id == 13);
    center_receive(&data,0); /* Native receipts stay entirely with the source. */
    assert(sample.team.data.rows[0].done == 1 && sample.team.data.rows[2].fresh == 1);
    team_tap(75,99);
    fail_detail = true;
    team_tap(240,229);
    assert(sample.team.dirty);
    uint32_t in_flight = center_poll(0); /* A failed paint must not dismiss anything. */
    fail_detail = false;
    wait_ticks(2);
    assert(card_visible && strstr(card_title,"Report"));
    assert(!app_hello_team_ack(&sample,in_flight)); /* Never mutate an earlier poll. */
    app_hello_team_result(&sample,in_flight,APP_HELLO_LOADED,&data);
    wait_ticks(2);
    uint32_t retry = center_poll(fresh);
    app_hello_team_result(&sample,retry,APP_HELLO_UNAVAILABLE,NULL);
    wait_ticks(2);
    assert(!card_visible && !strstr(card_title,"Report"));
    --data.item_count;
    data.rows[2] = (app_team_row_t){.flags=APP_TEAM_PRESENT,.state=APP_TEAM_IDLE};
    ++data.event;
    center_receive(&data,fresh);
    assert(!sample.team.data.rows[2].fresh && sample.team.data.rows[0].done == 1);
    center_receive(&data,0);
    press(GSP_HELLO_ACTION_LOCK_NOW);
    wait_ticks(2);
    assert(!home && app_hello_take_lock(&sample) && !sample.team.data.item_count &&
           !sample.team.cursor.detail.id && !center_rows[0] && !card_visible);
    puts("PASS installed sources, action categories, local detail receipts, failed render, retry and native unread");
}

static void test_center_queue(void)
{
    app_team_t data = {.event=21, .item_count=2, .rows={
        [2]={.flags=APP_TEAM_PRESENT,.state=APP_TEAM_DONE,.fresh=2}},
        .items={{.source=2,.type=APP_ITEM_FRESH,.id=0xabcd},
                {.source=2,.type=APP_ITEM_FRESH,.id=0xbcde}}};
    app_hello_unlock(&sample);
    present("ready",NULL);
    swipe(150,180,150,0);
    center_receive(&data,0);
    assert(on_panel(PANEL_TEAM) && strstr(center_title[0],"#ABCD"));
    team_tap(240,163);
    assert(card_visible && strstr(card_title,"#ABCD"));
    uint32_t first = center_poll(0xabcd);
    team_tap(75,99);
    team_tap(240,229);
    assert(card_visible && strstr(card_title,"#BCDE"));
    team_tap(75,99);
    team_tap(240,163);
    assert(app_hello_team_ack(&sample,first) == 0xabcd && sample.team.pending_count == 2);
    data.items[0] = data.items[1];
    data.rows[2].fresh = data.item_count = 1;
    ++data.event;
    app_hello_team_result(&sample,first,APP_HELLO_LOADED,&data);
    wait_ticks(2);
    assert(card_visible && strstr(card_title,"#ABCD")); /* Keep the detail already opened. */
    assert(sample.team.pending_count == 1); /* Painting the retained detail must not requeue it. */
    uint32_t second = center_poll(0xbcde);
    press(GSP_HELLO_ACTION_LOCK_NOW);
    wait_ticks(2);
    assert(!home && app_hello_take_lock(&sample) && !app_hello_team_ack(&sample,second));
    assert(!sample.team.pending_count && !sample.team.cursor.detail.id && !card_visible);
    app_hello_team_result(&sample,second,APP_HELLO_LOADED,&data);
    assert(!sample.team.data.item_count && !strstr(card_title,"#ABCD"));
    puts("PASS new completion queue, duplicate taps, stable detail and lock during receipt");
}

static void test_quota(void)
{
    app_team_t data = {.hour=12, .minute=10, .quota_count=7, .quotas={
        {.provider=APP_QUOTA_CODEX,.remaining=60,.threshold=60,.reset_minutes=1530,.label="周"},
        {.provider=APP_QUOTA_GEMINI,.remaining=59,.threshold=60,.reset_minutes=180,.label="5h"},
        {.provider=APP_QUOTA_GROK,.remaining=19,.threshold=0,.reset_minutes=23,.label="周"},
        {.provider=APP_QUOTA_DEEPSEEK,.remaining=APP_QUOTA_UNKNOWN,.threshold=APP_QUOTA_UNKNOWN,.reset_minutes=UINT32_MAX,
         .label="余额",.amount="¥42.00"},
        {.provider=APP_QUOTA_GEMINI,.remaining=2,.threshold=99,.flags=APP_QUOTA_STALE,.label="周"},
        {.provider=APP_QUOTA_GROK,.remaining=0,.threshold=100,.reset_minutes=0,.label="5h"},
        {.provider=APP_QUOTA_CODEX,.remaining=APP_QUOTA_UNKNOWN,.threshold=APP_QUOTA_UNKNOWN,.reset_minutes=UINT32_MAX}
    }};
    present("pin",NULL);
    app_hello_unlock(&sample);
    present("ready",NULL);
    swipe(300,170,-140,0);
    swipe(300,170,-140,0);
    assert(on_panel(PANEL_QUOTA) && !app_hello_take_usage(&sample) && !limits[0].visible);
    center_receive(&data,0);
    assert(!strcmp(limits[0].value,"60%") && limits[0].marker_x == 122 && limits[0].marker);
    assert(!limits[0].alert && limits[0].normal == 60 && strstr(limits[0].reset,"1天"));
    assert(strstr(limits[1].name,"Antigravity") && limits[1].alert && limits[1].hot == 59);
    assert(strstr(limits[1].status,"偏快") && limits[1].marker_x == 122);
    assert(limits[2].marker_x == 2 && limits[2].marker && limits[2].alert &&
           strstr(limits[2].status,"偏低") && strstr(limits[2].reset,"23"));
    assert(!strcmp(limits[3].value,"¥42.00") && !limits[3].marker && !limits[3].track &&
           !limits[3].alert && strstr(limits[3].reset,"无固定"));
    assert(!limits[4].marker && !limits[4].alert && strstr(limits[4].status,"延迟"));
    swipe(210,350,0,-160);
    assert(on_panel(PANEL_QUOTA) && sample.team.quota_page == 1 && limits[0].marker_x == 202);
    assert(limits[0].alert && !strcmp(limits[0].value,"0%") && strstr(limits[0].status,"耗尽"));
    assert(!limits[1].alert && !limits[1].marker && !limits[1].track && !strcmp(limits[1].value,"--"));
    assert(!limits[3].visible && !strstr(limits[3].value,"42"));
    swipe(210,180,0,160);
    assert(on_panel(PANEL_QUOTA) && !sample.team.quota_page && limits[3].visible);
    app_hello_team_result(&sample,center_poll(0),APP_HELLO_LEGACY,NULL);
    wait_ticks(2);
    assert(strstr(quota_wait,"更新") && !limits[0].visible && !limits[0].marker);
    assert(!limits[1].hot && !limits[1].alert && !strstr(limits[3].value,"42"));
    wait_ticks(120000 / TICK_MS);
    center_receive(&data,0);
    assert(limits[0].visible);
    press(GSP_HELLO_ACTION_LOCK_NOW);
    wait_ticks(2);
    assert(app_hello_take_lock(&sample) && !home && !sample.team.data.quota_count);
    for (unsigned i = 0; i < 5; ++i)
        assert(!limits[i].visible && !limits[i].marker && !limits[i].normal && !limits[i].hot &&
               !limits[i].alert && !strcmp(limits[i].value," "));
    puts("PASS remaining quota, pace and low warnings, reset countdown, stale data, balance and lock");
}

static uint16_t simulated_photo[240 * 320];

static void open_camera(void)
{
    present("ready", NULL);
    assert(sample.entry_visible && !sample.camera_visible);
    press(GSP_HELLO_ACTION_SHUTTER);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    press(GSP_HELLO_ACTION_OPEN_CAMERA);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_OPEN);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    app_hello_status(&sample, "preview", NULL);
    assert(!app_hello_camera_cancelled(&sample));
}

static void test_camera(void)
{
    present("pin", NULL);
    press(GSP_HELLO_ACTION_OPEN_CAMERA);
    press(GSP_HELLO_ACTION_SHUTTER);
    press(GSP_HELLO_ACTION_UPLOAD);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    assert(app_hello_camera_cancelled(&sample));
    assert(!app_hello_camera_frame(&sample, simulated_photo));
    app_hello_unlock(&sample);
    open_camera();
    wait_ticks(25);
    assert(sample.camera_visible && sample.waiting_visible && !sample.entry_visible);
    press(GSP_HELLO_ACTION_SHUTTER);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    app_hello_environment_t input = {.present=true, .light=0, .motion=true, .upper=true};
    feed_board(input, 20);
    swipe(240, 214, -142, 0);
    assert(on_panel(PANEL_HOME) && app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    press(GSP_HELLO_ACTION_CANCEL_CAMERA);
    assert(app_hello_camera_cancelled(&sample));
    assert(app_hello_camera_error(&sample) == ESP_GSP_OK);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_CANCEL);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    open_camera();
    /* The worker may publish before GSP processes the preview status. */
    simulated_photo[0] = 12;
    assert(app_hello_camera_frame(&sample, simulated_photo));
    simulated_photo[0] = 19;
    wait_ticks(2);
    assert(sample.live_visible && !sample.frozen_visible && borrowed && borrowed[0] == 12);
    // A stream restart may replace the canvas in one tick. Discard a stale
    // shutter and require a fresh guard even if the live layer stayed visible.
    wait_ticks(25);
    press(GSP_HELLO_ACTION_SHUTTER);
    assert(sample.camera == APP_HELLO_CAMERA_SHUTTER);
    app_hello_status(&sample, "preview", NULL);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    assert(app_hello_camera_frame(&sample, simulated_photo));
    wait_ticks(2);
    assert(sample.live_visible && borrowed && borrowed[0] == 19);
    press(GSP_HELLO_ACTION_SHUTTER);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    wait_ticks(24);
    press(GSP_HELLO_ACTION_UPLOAD);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    press(GSP_HELLO_ACTION_SHUTTER);
    /* A frame in progress at tap time may finish before the worker observes the tap. */
    assert(app_hello_camera_frame(&sample, simulated_photo));
    simulated_photo[0] = 20;
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_SHUTTER);
    press(GSP_HELLO_ACTION_SHUTTER);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    assert(!app_hello_camera_cancelled(&sample));
    present("review", NULL);
    assert(sample.frozen_visible && !sample.live_visible && borrowed[0] == 19);
    assert(!app_hello_camera_frame(&sample, simulated_photo));
    press(GSP_HELLO_ACTION_UPLOAD);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    wait_ticks(25);
    press(GSP_HELLO_ACTION_RETAKE);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_RETAKE);
    assert(!app_hello_camera_cancelled(&sample));
    present("preview", NULL);
    assert(!borrowed && !sample.live_visible && !sample.frozen_visible && sample.waiting_visible);
    wait_ticks(25);
    press(GSP_HELLO_ACTION_SHUTTER);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    assert(app_hello_camera_frame(&sample, simulated_photo));
    simulated_photo[0] = 23;
    assert(app_hello_camera_frame(&sample, simulated_photo));
    wait_ticks(25);
    assert(borrowed[0] == 23 && !sample.waiting_visible);
    press(GSP_HELLO_ACTION_SHUTTER);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_SHUTTER);
    present("review", NULL);
    wait_ticks(25);
    press(GSP_HELLO_ACTION_UPLOAD);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_UPLOAD);
    assert(!app_hello_camera_cancelled(&sample));
    press(GSP_HELLO_ACTION_UPLOAD);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    present("reading", NULL);
    assert(!borrowed && !sample.camera_visible && app_hello_camera_cancelled(&sample));
    const char *states[]={"reading","approve","record","think","speak","reply","more","error"};
    for (size_t i=0; i<sizeof(states)/sizeof(*states); ++i) {
        present(states[i],"测试");
        press(GSP_HELLO_ACTION_OPEN_CAMERA);
        wait_ticks(25);
        press(GSP_HELLO_ACTION_SHUTTER);
        press(GSP_HELLO_ACTION_UPLOAD);
        assert(!sample.entry_visible && app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    }
    open_camera();
    assert(app_hello_camera_frame(&sample, simulated_photo));
    wait_ticks(25);
    press(GSP_HELLO_ACTION_SHUTTER);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_SHUTTER);
    present("review", NULL);
    wait_ticks(25);
    press(GSP_HELLO_ACTION_UPLOAD);
    /* Even a busy mailbox cannot lose a cancel or leak the queued upload. */
    pthread_mutex_lock(&sample.lock);
    press(GSP_HELLO_ACTION_CANCEL_CAMERA);
    pthread_mutex_unlock(&sample.lock);
    assert(app_hello_camera_cancelled(&sample));
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_CANCEL);
    present("ready", NULL);
    assert(!borrowed && !sample.camera_pending && sample.entry_visible);
    open_camera();
    assert(app_hello_camera_frame(&sample, simulated_photo));
    reject_frame = true;
    wait_ticks(25);
    reject_frame = false;
    assert(app_hello_camera_cancelled(&sample) && !borrowed);
    assert(app_hello_camera_error(&sample) == ESP_GSP_ERR_NO_MEM);
    press(GSP_HELLO_ACTION_SHUTTER);
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_CANCEL);
    open_camera();
    assert(app_hello_camera_error(&sample) == ESP_GSP_OK);
    assert(app_hello_camera_frame(&sample, simulated_photo));
    wait_ticks(25);
    press(GSP_HELLO_ACTION_SHUTTER);
    assert(app_hello_camera_frame(&sample, simulated_photo));
    press(GSP_HELLO_ACTION_LOCK_NOW);
    assert(!home && app_hello_take_lock(&sample) && app_hello_camera_cancelled(&sample));
    wait_ticks(1);
    assert(!borrowed && !sample.camera_pending && !sample.camera_visible);
    assert(!app_hello_camera_frame(&sample, simulated_photo));
    assert(app_hello_take_camera(&sample) == APP_HELLO_CAMERA_IDLE);
    puts("PASS camera preview, same-frame freeze, retake, upload, guard, sensor isolation, cancel, render failure and lock");
}

static void *producer(void *payload) {
    for(int i=0; i<10000; ++i)
        app_hello_status(&sample,"reply",payload);
    return NULL;
}
int main(void) {
    assert(!pthread_mutex_init(&sample.lock,NULL));
    char reply[321]={0};
    for(unsigned i=0;i<80;i++)strcat(reply,"汉");
    char reconstructed[321]={0};
    assert(layout_text(&sample,reply)==5);
    for(int i=0;i<5;++i){
        assert(strlen(sample.rows[i])==48);
        strcat(reconstructed,sample.rows[i]);
    }
    assert(!strcmp(reply,reconstructed));
    memset(reply,0,sizeof reply);
    for(int i=0;i<80;++i)strcat(reply,"😊");
    assert(layout_text(&sample,reply)==5);
    for(int i=0;i<5;++i)assert(strlen(sample.rows[i])==64);
    assert(layout_text(&sample,"\xF5\x80")==0);
    assert(layout_text(&sample,"短句\xE3\x80")==1);
    assert(!strcmp(sample.rows[0],"短句"));
    char a[]="你好，Bridge。", b[]="Hermes 任务测试";
    pthread_t one,two;
    assert(!pthread_create(&one,NULL,producer,a));
    assert(!pthread_create(&two,NULL,producer,b));
    for(int i=0;i<10000;i++){
        if(pthread_mutex_trylock(&sample.lock)==0){
            if(sample.pending.view){
               assert(!strcmp(sample.pending.text,a)||!strcmp(sample.pending.text,b));
            }
            pthread_mutex_unlock(&sample.lock);
        }
    }
    assert(!pthread_join(one,NULL));
    assert(!pthread_join(two,NULL));
    app_hello_status(&sample,"reply",a);
    a[0]='x';
    assert(!strcmp(sample.pending.text,"你好，Bridge。"));
    sample.decode = calloc(1,sizeof(*sample.decode));
    assert(sample.decode);
    atomic_init(&sample.decode->refs,1);
    atomic_init(&sample.decode->busy,false);
    atomic_init(&sample.decode->result,0);
    test_pin();
    test_review();
    app_hello_take_lock(&sample);
    test_pet();
    test_usage();
    test_interaction();
    test_team_batch();
    test_team_reconnect();
    test_team_sleep();
    test_panel_tickets();
    test_team();
    test_center_items();
    test_center_queue();
    test_quota();
    test_camera();
    assert(atomic_load(&sample.decode->refs)==1);
    drop_decode(sample.decode);
    assert(!pthread_mutex_destroy(&sample.lock));
    fprintf(stdout,"PASS 80 Hanzi, 80 four-byte scalars, incomplete UTF-8, 20k concurrent worker messages and copied caller lifetime, masked PIN, approval paging, Jesnieco voice, touch and lock states\n");
}
