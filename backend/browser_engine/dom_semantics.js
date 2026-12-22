// Pure helper expression for an isolated, fixed inspector. No dynamic page scripts.
// Local DOM fallback only. Prefer browser-computed roles and names where available.
(el => {
  const tag = el.localName;
  const attr = k => el.getAttribute(k);
  const role = (attr("role") || "").trim().toLowerCase().split(/\s+/)[0];
  const roles = new Map(Object.entries({
    button:"Button",link:"Hyperlink",textbox:"Edit",searchbox:"Edit",tab:"TabItem",
    checkbox:"CheckBox",switch:"CheckBox",radio:"RadioButton",combobox:"ComboBox",
    menuitem:"MenuItem",menuitemcheckbox:"MenuItem",menuitemradio:"MenuItem",
    slider:"Slider",spinbutton:"Spinner",listbox:"List",option:"ListItem",treeitem:"TreeItem"
  }));
  const native = new Map(Object.entries({
    checkbox:"CheckBox",radio:"RadioButton",button:"Button",submit:"Button",
    reset:"Button",image:"Button",range:"Slider",number:"Spinner",file:"File",
    text:"Edit",password:"Edit",email:"Edit",search:"Edit",url:"Edit",tel:"Edit"
  }));
  if (tag==="input" && el.type==="hidden") return null;
  const type = roles.get(role) ||
    (tag==="input" ? native.get(el.type) :
     tag==="textarea" || el.isContentEditable ? "Edit" :
     tag==="select" ? (el.multiple || el.size>1 ? "List":"ComboBox") :
     tag==="a" && el.hasAttribute("href") ? "Hyperlink" :
     tag==="button" || tag==="summary" ? "Button" : undefined);
  if (!type) return null;
  const tri = name => {
    const value = (attr(name)||"").trim().toLowerCase();
    return value==="true" ? true : value==="false" ? false : null;
  };
  const current = (attr("aria-current")||"").trim().toLowerCase();
  const checked = tag==="input" && ["checkbox","radio"].includes(el.type)
    ? (el.indeterminate ? "mixed" : !!el.checked)
    : (attr("aria-checked")==="mixed" ? "mixed" : tri("aria-checked"));
  return {control_type:type,expanded:tri("aria-expanded"),checked,
    selected:tri("aria-selected"),current:!!current && current!=="false",
    is_password:tag==="input" && el.type==="password"};
})
