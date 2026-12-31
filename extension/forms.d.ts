// The types of forms.js, for the frontend's test of it.
export type Field = {
  label: string;
  type: "text" | "email" | "phone" | "file" | "select" | "radio" | "checkbox" | "textarea" | "month" | "password";
  required: boolean;
  options: string[];
  section: string | null; // the name of its add-another section; null outside one
  multiple?: true; // a file input taking several files
  max_chars?: number; // a text box's maxlength, when it has one
  unnamed?: true; // without values: no name yet, its label is its control's type
  value?: string | string[] | null; // with values: what it shows, but a file input
  file?: string | null; // with values: a file input's files' names, joined by ", "
};
export function readForm(root?: Document | null, open?: boolean, values?: boolean): Promise<Field[]>;
